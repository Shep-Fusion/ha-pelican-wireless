"""Emergency controls: shut down a rooftop unit's zones, lock every keypad, and which emails to forward.

A hold pushes fixed settings to a set of thermostats and keeps them there: each poll puts back
any thermostat that drifted (a schedule, someone at the wall, a group push). The settings each
thermostat had before are saved first, and turning the hold off puts them back, retrying after
each poll until every thermostat has taken them.

- Shut down <unit>: system Off and schedule Off on every zone of that rooftop unit (or on the
  thermostats without one), and shelter in place on. Pelican's API can't switch the unit itself
  off, but with no zone calling and no schedule it doesn't run.
- Lock all keypads: front keypad off on every thermostat.

Email forwarding during shelter in place: only mail from the sender (its domain, or the exact
address at a public mail provider) of an email that turned shelter in place on, and only mail
whose sender Gmail verified (DMARC pass for that domain). Nothing else in the inbox, such as a
sign-in code, can reach Slack this way.
"""

from __future__ import annotations

import asyncio
from email.utils import parseaddr
import logging
import re
from typing import Any, Callable

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .api import PelicanConnectionError, PelicanError
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

SHUTDOWN = {"system": "Off", "schedule": "Off"}
KEYPADS_LOCKED = {"frontKeypad": "Off"}
STANDALONE = "standalone"  # the hold key for thermostats without a zone controller
MAX_ACTIVATIONS = 20

# Public mail providers: anyone can have an address there, so only the exact address counts.
PUBLIC_MAIL = {
    "gmail.com", "googlemail.com", "yahoo.com", "ymail.com", "outlook.com", "hotmail.com", "live.com",
    "msn.com", "icloud.com", "me.com", "mac.com", "aol.com", "proton.me", "protonmail.com", "gmx.com",
    "mail.com", "zoho.com", "comcast.net", "att.net", "sbcglobal.net", "verizon.net",
}


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def sender_address(sender: str) -> str:
    """The bare address of 'Name <a@b.c>', lower case; '' if there is none."""
    address = parseaddr(_text(sender))[1].strip().lower()
    return address if re.fullmatch(r"[^@\s]+@[a-z0-9.-]+\.[a-z]{2,}", address) else ""


def sender_key(sender: str) -> str:
    """What forwarding matches on: '@domain', or the exact address at a public mail provider."""
    address = sender_address(sender)
    if not address:
        return ""
    domain = address.split("@", 1)[1]
    return address if domain in PUBLIC_MAIL else f"@{domain}"


def key_matches(key: str, sender: str) -> bool:
    address = sender_address(sender)
    if not address or not key:
        return False
    return address == key if not key.startswith("@") else address.split("@", 1)[1] == key[1:]


def _header(headers: Any, name: str) -> str:
    """The first (topmost: added by the receiving server) value of a header, by name in any case."""
    if not isinstance(headers, dict):
        return ""
    for key, value in headers.items():
        if isinstance(key, str) and key.lower() == name.lower():
            if isinstance(value, (list, tuple)):
                value = value[0] if value else ""
            return _text(value)
    return ""


def dmarc_verified(headers: Any, sender: str) -> bool:
    """Gmail checked the From domain: dmarc=pass with header.from equal to the sender's domain.

    Only the topmost Authentication-Results header counts: Gmail adds it above everything the
    sender wrote, so a forged one further down is never read.
    """
    address = sender_address(sender)
    results = _header(headers, "Authentication-Results")
    if not address or not results:
        return False
    domain = address.split("@", 1)[1]
    for clause in results.split(";"):
        clause = clause.strip().lower()
        if clause.startswith("dmarc="):
            found = re.search(r"header\.from=([a-z0-9.-]+)", clause)
            return clause.startswith("dmarc=pass") and bool(found) and found.group(1) == domain
    return False


def forward_decision(shelter: dict[str, Any] | None, sender: str, headers: Any) -> tuple[bool, str]:
    """Whether to forward this email to Slack now, and why (or why not)."""
    if shelter is None:
        return False, "shelter in place is off"
    keys = shelter.get("email_senders") or []
    if not keys:
        return False, "shelter in place wasn't started by a verified email"
    if not any(key_matches(k, sender) for k in keys):
        return False, "not from the sender that started shelter in place"
    if not dmarc_verified(headers, sender):
        return False, "the sender couldn't be verified (no DMARC pass)"
    return True, "from the sender that started shelter in place, verified"


def activation_record(source: str, reason: str, sender: str = "", headers: Any = None) -> dict[str, Any]:
    """What turned an emergency control on; an email sender is kept only if Gmail verified it."""
    record: dict[str, Any] = {
        "at": dt_util.now().isoformat(timespec="seconds"),
        "source": _text(source).strip()[:40] or "manual",
        "reason": _text(reason).strip()[:300],
    }
    if sender:
        key = sender_key(sender)
        verified = bool(key) and dmarc_verified(headers, sender)
        record["email_sender"] = sender_address(sender)
        record["email_verified"] = verified
        if verified:
            record["email_key"] = key
    return record


def add_activation(record: dict[str, Any], activation: dict[str, Any] | None) -> None:
    """Note an activation in a hold or shelter record (newest last), and its verified email sender."""
    if not activation:
        return
    activations = record.setdefault("activations", [])
    activations.append(activation)
    del activations[:-MAX_ACTIVATIONS]
    if key := activation.get("email_key"):
        keys = record.setdefault("email_senders", [])
        if key not in keys:
            keys.append(key)


class EmergencyManager:
    """Shutdown holds (one per zone controller, one for thermostats without one) and the keypad lock."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, coordinator: Any) -> None:
        self.hass = hass
        self.entry = entry
        self.coordinator = coordinator
        self._store: Store[dict[str, Any]] = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}.emergency")
        # Active holds: {key: {"since", "previous": {serial: {attr: value or None}}, "failed": {serial: name}, "activations"}}
        self.holds: dict[str, dict[str, Any]] = {}
        # After a hold: settings still to put back, {serial: {attr: value}}.
        self.restore: dict[str, dict[str, str]] = {}
        self._lock = asyncio.Lock()
        self._listeners: list[Callable[[], None]] = []

    # -- listeners and storage -------------------------------------------------------------

    @callback
    def add_listener(self, cb: Callable[[], None]) -> CALLBACK_TYPE:
        self._listeners.append(cb)
        return lambda: self._listeners.remove(cb)

    @callback
    def _notify(self) -> None:
        for cb in list(self._listeners):
            cb()

    async def async_start(self) -> None:
        stored = await self._store.async_load() or {}
        self.holds = {k: v for k, v in (stored.get("holds") or {}).items() if isinstance(v, dict)}
        self.restore = {k: v for k, v in (stored.get("restore") or {}).items() if isinstance(v, dict)}
        self.entry.async_on_unload(self.coordinator.async_add_listener(self._after_poll))

    async def _save(self) -> None:
        await self._store.async_save({"holds": self.holds, "restore": self.restore})

    # -- what each hold covers -------------------------------------------------------------

    def shutdown_keys(self) -> list[str]:
        """One shutdown per zone controller, plus one for thermostats without a zone controller."""
        data = self.coordinator.data or {}
        keys = [f"shutdown_{s}" for s in sorted(getattr(self.coordinator, "controllers", {}) or {})]
        if any(not self._controller_of(d) for d in data.values()):
            keys.append(f"shutdown_{STANDALONE}")
        return keys

    def _controller_of(self, d: dict[str, Any]) -> str:
        controller = d.get("zoneController")
        return controller if isinstance(controller, str) and controller in (getattr(self.coordinator, "controllers", {}) or {}) else ""

    def targets(self, key: str) -> list[str]:
        data = self.coordinator.data or {}
        if key == "keypads":
            return list(data)
        if key == f"shutdown_{STANDALONE}":
            return [s for s, d in data.items() if not self._controller_of(d)]
        if key.startswith("shutdown_"):
            controller = key[len("shutdown_"):]
            return [s for s, d in data.items() if self._controller_of(d) == controller]
        return []

    def label(self, key: str) -> str:
        """'AC-2', '1st Floor' (the only thermostat without a controller) or 'other thermostats'."""
        data = self.coordinator.data or {}
        if key == "keypads":
            return "all keypads"
        if key == f"shutdown_{STANDALONE}":
            names = [_text(d.get("name")) or s for s, d in data.items() if not self._controller_of(d)]
            return names[0] if len(names) == 1 else "thermostats without a rooftop controller"
        controller = key[len("shutdown_"):]
        c = (getattr(self.coordinator, "controllers", {}) or {}).get(controller) or {}
        return _text(c.get("name")) or controller

    @staticmethod
    def values(key: str) -> dict[str, str]:
        return KEYPADS_LOCKED if key == "keypads" else SHUTDOWN

    def held_serials(self) -> set[str]:
        """Thermostats a shutdown holds: schedule groups leave them alone meanwhile."""
        held: set[str] = set()
        for key, hold in self.holds.items():
            if key.startswith("shutdown_"):
                held |= set(hold.get("previous", {}))
        return held

    def is_on(self, key: str) -> bool:
        return key in self.holds

    def report(self, key: str) -> dict[str, Any]:
        """Each covered thermostat as last polled: holding, not yet, or unreachable (names)."""
        hold = self.holds.get(key) or {}
        data = self.coordinator.data or {}
        wanted = self.values(key)
        out: dict[str, Any] = {"holding": [], "not_yet": [], "unreachable": []}
        for serial in hold.get("previous", {}):
            d = data.get(serial) or {}
            name = _text(d.get("name")) or serial
            if _text(d.get("statusDisplay")) == "Unreachable":
                out["unreachable"].append(name)
            elif all(_text(d.get(a)).lower() == v.lower() for a, v in wanted.items()):
                out["holding"].append(name)
            else:
                out["not_yet"].append(name)
        out["refused"] = sorted((hold.get("failed") or {}).values())
        out["not_restored_yet"] = sorted(
            _text((data.get(s) or {}).get("name")) or s for s, v in self.restore.items() if set(v) & set(wanted)
        )
        return {k: sorted(v) if isinstance(v, list) else v for k, v in out.items()}

    # -- on, off, and keeping it --------------------------------------------------------

    async def async_set(self, key: str, on: bool, activation: dict[str, Any] | None = None) -> None:
        async with self._lock:
            if on:
                await self._on(key, activation)
            elif key in self.holds:
                await self._off(key)
        if on and key.startswith("shutdown_") and self.coordinator.override is not None:
            await self.coordinator.override.async_set_shelter(True, activation)
        self.coordinator.boost()
        await self.coordinator.async_request_refresh()
        self._notify()

    def _record(self, key: str, serials: list[str]) -> None:
        """Save the current settings of thermostats the hold doesn't know yet (unknown ones as None)."""
        hold = self.holds[key]
        previous = hold.setdefault("previous", {})
        data = self.coordinator.data or {}
        for serial in serials:
            if serial in previous:
                continue  # the setting from when the hold started is kept
            pending = self.restore.get(serial, {})
            d = data.get(serial) or {}
            saved: dict[str, Any] = {}
            for attr in self.values(key):
                if attr in pending:
                    saved[attr] = pending.pop(attr)  # still waiting to be restored: that's the original
                else:
                    value = _text(d.get(attr)).strip()
                    saved[attr] = value or None  # never guessed: not restored afterwards
            previous[serial] = saved
            if serial in self.restore and not self.restore[serial]:
                del self.restore[serial]

    async def _push(self, key: str, serials: list[str]) -> int:
        """Send the hold's settings; how many Pelican accepted. The first connection failure ends the pass."""
        hold = self.holds[key]
        failed = hold.setdefault("failed", {})
        data = self.coordinator.data or {}
        accepted = 0
        for serial in serials:
            try:
                await self.coordinator.api.set_attributes(serial, dict(self.values(key)))
            except PelicanConnectionError as err:
                _LOGGER.warning("Pelican %s: Pelican didn't answer (%s); retrying after the next good poll", self.label(key), err)
                break
            except PelicanError as err:
                failed[serial] = _text((data.get(serial) or {}).get("name")) or serial
                _LOGGER.error("Pelican %s: %s refused: %s", self.label(key), failed[serial], err)
                continue
            failed.pop(serial, None)
            accepted += 1
        await self._save()
        return accepted

    async def _on(self, key: str, activation: dict[str, Any] | None) -> None:
        if key not in self.holds:
            self.holds[key] = {"since": dt_util.now().isoformat(timespec="seconds"), "previous": {}, "failed": {}}
        add_activation(self.holds[key], activation)
        serials = self.targets(key)
        self._record(key, serials)
        await self._save()  # originals first, before any thermostat is touched
        await self._push(key, serials)
        _LOGGER.warning("Pelican emergency: %s ON (%d thermostats)", self.label(key), len(serials))

    async def _off(self, key: str) -> None:
        hold = self.holds.pop(key)
        wanted = self.values(key)
        for serial, saved in (hold.get("previous") or {}).items():
            # Only settings that were known and different (one already locked stays as it is).
            known = {
                a: v for a, v in saved.items() if isinstance(v, str) and v and v.lower() != wanted.get(a, "").lower()
            }
            if known:
                self.restore.setdefault(serial, {}).update(known)
        await self._save()
        left = await self._restore()
        _LOGGER.warning("Pelican emergency: %s OFF%s", self.label(key), f"; not restored yet: {', '.join(left)}" if left else "")

    async def _restore(self) -> list[str]:
        data = self.coordinator.data or {}
        left: list[str] = []
        try:
            for serial, values in list(self.restore.items()):
                if any(serial in h.get("previous", {}) and set(values) & set(self.values(k)) for k, h in self.holds.items()):
                    continue  # held again meanwhile: restored when that hold ends
                try:
                    await self.coordinator.api.set_attributes(serial, dict(values))
                except PelicanConnectionError:
                    left += [_text((data.get(s) or {}).get("name")) or s for s in self.restore]
                    break
                except PelicanError as err:
                    left.append(_text((data.get(serial) or {}).get("name")) or serial)
                    _LOGGER.debug("Pelican emergency: couldn't restore %s yet: %s", serial, err)
                    continue
                self.restore.pop(serial, None)
        finally:
            await self._save()
        return left

    @callback
    def _after_poll(self) -> None:
        self._notify()
        if self._lock.locked() or not getattr(self.coordinator, "last_update_success", True):
            return
        data = self.coordinator.data or {}
        todo: dict[str, list[str]] = {}
        for key, hold in self.holds.items():
            wanted = self.values(key)
            serials = []
            for serial in self.targets(key):
                d = data.get(serial) or {}
                if _text(d.get("statusDisplay")) == "Unreachable":
                    continue
                if serial not in hold.get("previous", {}) or serial in hold.get("failed", {}) or any(
                    _text(d.get(a)).lower() != v.lower() for a, v in wanted.items()
                ):
                    serials.append(serial)
            if serials:
                todo[key] = serials
        if todo or self.restore:
            self.entry.async_create_background_task(self.hass, self._keep(todo), f"{DOMAIN} emergency")

    async def _keep(self, todo: dict[str, list[str]]) -> None:
        accepted = 0
        async with self._lock:
            for key, serials in todo.items():
                if key in self.holds:
                    self._record(key, serials)
                    accepted += await self._push(key, serials)
            if self.restore:
                await self._restore()
        if accepted:
            self.coordinator.boost()
        self._notify()
