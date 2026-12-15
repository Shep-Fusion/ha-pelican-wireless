# Notes for Claude

## Releasing

Each change ships the same way: bump `version` in `custom_components/pelican/manifest.json`, put the version in the commit title (e.g. `Fix something (v0.5.5)`), open a pull request into `main`, merge it, then create a GitHub release tagged `vX.Y.Z` on `main`. HACS offers the update only once the release exists.

Claude sessions can't create releases through the GitHub API (it answers 403). So whenever a release is due, always give the user a **prefilled release link** they can open and publish with one click, with the tag, target, title and notes filled in:

```
https://github.com/Shep-Fusion/ha-pelican-wireless/releases/new?tag=vX.Y.Z&target=main&title=vX.Y.Z&body=<URL-encoded release notes>
```

Build it with `urllib.parse.urlencode(..., quote_via=urllib.parse.quote)` so the notes keep their line breaks and Markdown. Give the link as a Markdown link, and do this every time something is published through GitHub, without being asked.
