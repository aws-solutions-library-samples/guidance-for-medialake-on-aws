# Split sentences (async)

Submit sentence splitting over aligned words, wait, and collect the sentences.

Made of: `split-sentences-submit → wait-for-async-job → split-sentences`.

A block is authoring vocabulary: dropping it places these nodes with their connections and the values they read from each other; the Step Function compiles them exactly as if placed one at a time.
