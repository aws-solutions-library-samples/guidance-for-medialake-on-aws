### Real connection tests for TAMS integrations

Testing a TAMS integration now asks the store's token endpoint for a token, checks the scopes it
grants and calls the store's service endpoint, then shows each check, the reason for a failure
and what it learned: the store and token hosts, the granted scopes and the store's API version.
A TAMS connector that creates sources for derived assets now refuses a write integration that is
missing, is the read integration, points at another store or fails that test, when you set it,
instead of failing later when the first cut is written.
