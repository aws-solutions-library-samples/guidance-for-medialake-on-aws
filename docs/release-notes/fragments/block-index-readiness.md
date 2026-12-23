- **schema:** The block screen's index panel now shows, for each flagged field, whether the search
  index has taken it yet: applied, being applied or failed, with the reason the index gave. The
  panel refreshes every few seconds while a field is being applied and stops when all are settled.
  It reads the new `GET /indexes/content-indexes/{family}/paths?namespace=` (`search:read`), which
  answers from the index service's own record and does not query the search cluster.
