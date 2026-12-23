### Release flags for platform admins

A new feature can now ship switched off and be turned on for the whole deployment from one
place, with no redeploy. A platform operator sets each release flag on or off (or back to its
default) on the **Release flags** screen, and the change reaches the web app and the services
within about a minute. Every change is recorded in the audit log with who made it. A flag lives
for a few weeks: it carries an owner and a removal date, and the build fails once the date has
passed, so a finished feature does not keep an old code path behind it. The list is empty in
this release. Tenant admins cannot change a release flag, and `PATCH /config/release-flags` and
`GET /config/release-flags` are for platform operators only.
