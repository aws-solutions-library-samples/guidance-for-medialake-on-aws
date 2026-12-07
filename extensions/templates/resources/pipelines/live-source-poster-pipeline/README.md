# Live Source Posters

Gives a live video source and every asset derived from it a picture. Runs once per asset: the trigger is the assets service's `MediaWindowReady` filtered to the first window placed on an asset (`first_window` true) with a picture (`media_type` video). `fetch` (Stage Media Range, clip only) stages that window through the owning connector's read route and `poster` takes a frame two seconds in as the asset's `still/thumbnail`. When the window was placed on a derived asset, the same frame also becomes the source asset's newest poster, so the source's card shows what is on now.

`onlyIfAbsent` is on: a poster somebody set by hand is never replaced. Installs alone, or as part of the `live-source-essentials` package.
