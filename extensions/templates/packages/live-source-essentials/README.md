# Live Source Essentials

What makes a live source's assets usable, with no analysis: a poster for the source and for every asset derived from it, taken from the first window placed on each. The pipeline is an ordinary pipeline started by an assets-service event (`MediaWindowReady`) that every connector's live source produces, so one install serves every live-source connector the tenant has; nothing in the package names a connector, store or integration.

`live-source-poster-pipeline` runs once per asset on its first announced window with a picture.

A derived asset is not turned into a file of its own: it plays its origin over its range, or its own store Source when its TAMS connector writes one (the TAMS Default Pipelines package). Releases before 2.0.0 also installed a materialize pipeline; it is removed.
