# Shot

Camera-shot boundaries detected in the video — the finest structural cut.

This template governs the lane `structure.shots`. It is **not** the lane the shipped shot detector writes: `shot-detection-pipeline` (`shot-plan` → `shot-embed` → `shot-detect`) publishes the platform-seeded lane `video.shots`, which every deployment has without an import and whose `shotType` vocabulary is closed to what the detector emits. Import this template when a tenant wants to author or ingest its own structural cut — an editorial EDL, an external classifier — under an open `shotType` enum with `cameraMotion`. To read shots the detector found, read `video.shots`.
