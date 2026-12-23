- **web:** Spaces (the launcher, the Space screens and the Spaces layout) is behind the new
  release flag `spaces`, off by default. With it off every user keeps the console layout, and the
  addresses `/s/...`, `/spaces` and `/settings/spaces` show "Page not found". A platform operator
  turns it on for the whole deployment on the Release flags screen; see the `spaces` example in
  `openwiki/runbooks/runbook-release-flags.md` before doing so.
- **web:** This is the first release flag, so the web app now asks the Config service for the
  flag list on every page load and once a minute from every open tab. On a browser's first load
  after the upgrade the page can stay blank for up to 3 seconds while it waits for that answer.
