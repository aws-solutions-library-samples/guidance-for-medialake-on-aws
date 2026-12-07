# Align words (async)

Submit a word-alignment job, wait for it, and collect the aligned words. The three nodes every async job needs, wired so the collector reads the job the submitter started.

Made of: `align-words-submit → wait-for-async-job → align-words`.

A block is authoring vocabulary: dropping it places these nodes with their connections and the values they read from each other; the Step Function compiles them exactly as if placed one at a time.
