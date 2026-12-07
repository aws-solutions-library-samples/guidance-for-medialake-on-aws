# Transcribe Window (Submit & Wait)

Submits ONE planned window's transcription as an async Models job and parks the Map iteration on a Step Functions task token until the job's completion event resumes it. No Lambda runs while the job queues, so a backlog of any depth costs wall time rather than a timeout. Pair with transcribe-window-collect after the Map.
