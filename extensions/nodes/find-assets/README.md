# Find Assets

Asks the asset service which asset holds a checksum, sits at a storage location, or carries an
identifier. It returns what the service answers and nothing else: a value that matches nothing is
listed under `missing`, never guessed.

Checksum lookups use `CRC64NVME`, the only algorithm the service accepts, and return the first
asset the service holds for each value. A location is a storage root id and an object key. An
identifier is a scope and values; one value can match several assets, and all of them are returned.
A list of N values is N lookups.

The checksum and location routes name the representation that holds the bytes, so `items` carries
its `representation_id`. A location held by a quarantined duplicate has no asset yet: it is listed
under `pending_review` with the candidate id. The step leaves by `found` when at least one asset
was found, otherwise by `not_found`. `fail_when_missing` fails the step instead when any lookup
(a pending review counts) resolves to no asset. An unknown storage root fails the step.
