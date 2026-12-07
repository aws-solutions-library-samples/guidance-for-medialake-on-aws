"""Runtime models — the trusted driver registry, ModelPackage manifests and the driver interface.


The domain modules here (everything except a driver's own ``drivers/<id>/`` control
adapter) import no AWS SDK and do no network I/O. Imports inside the package are
relative so it runs both as ``models.runtime`` (tests, CI) and under whatever root a
worker bundle unpacks it at.
"""
