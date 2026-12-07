### Live TAMS sources update within seconds

A TAMS connector can now let the store announce new media instead of asking it every few
minutes: set **How new media is found** to **Webhook from the store** and give the connector a
write integration with the read and write scopes. Media Lake registers a webhook in the store,
keeps it repaired, rotates its key every 30 days and removes it when you switch back or delete
the connector. A safety check still reads every source on a schedule you choose, so nothing is
missed if a notification is lost. Checking on a schedule stays the default and needs no
public endpoint.

Live sources and their cuts now also show where the store's media still begins once the store
deletes old media, and say so when none is left; the asset and its analysis results are kept.
