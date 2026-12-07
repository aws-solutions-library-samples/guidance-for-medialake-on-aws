"""Test cleanup worker package.

Deletes ephemeral AWS resources tagged ``mlake:test=true`` whose TTL
(``mlake:ttl``) has already elapsed. Runs on a 5-minute schedule.

"""
