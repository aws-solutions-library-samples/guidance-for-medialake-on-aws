- **media:** A TAMS timestamp's part after the colon is now read as a count of nanoseconds, as
  TAMS defines it (`10:5` is 10 seconds and 5 nanoseconds). The TAMS playback and preview
  routes and the player's reading of a resolve's `origin` took it as a decimal fraction
  (`10:5` as 10.5 seconds), so a time with fewer than 100,000,000 nanoseconds was read up to a
  second late: a requested range on a 6.006 second segment boundary reached the store 594
  milliseconds late, and moments on an asset starting just after a whole second were cued late.
