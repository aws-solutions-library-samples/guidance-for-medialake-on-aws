- **connectors:** A TAMS connector now says how its store stamps time. "Store clock" is TAI (the
  TAMS standard, and the default) or UTC, and "Clock offset (seconds)" corrects a store whose
  stamps run a fixed amount early or late. Choose UTC when the times on the asset page are 37
  seconds behind the picture. Each new hour of a live source starts on the real hour; on a TAI
  store that is 37 seconds later than before, and hours already made keep their times. The hour
  open when you change the setting may overlap the next or miss up to the difference, once.
  Upgrade each TAMS connector to 1.2.0: the TAMS pipelines stop for a source whose connector has
  not recorded its clock.
- **assets:** The player on a live source counts time into the asset (hours, minutes, seconds)
  instead of a frame timecode, which started from the store's raw stamp and drifted from the
  clock. The local time of day stays on the timeline and the "Recorded" line.
