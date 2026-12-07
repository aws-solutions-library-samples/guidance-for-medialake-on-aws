# Episodic scene extraction — historical bodies kept as evidence

Historical `episodic-scene-extraction-pipeline` and `episodic-scene-extraction-suite`
bodies that reproduce the defects four guards in `backend/tests/` catch. They are test
data, not catalog entries.

A reproduction case built from a body that carried the defect proves two things: that the
check fires, and that the guard catches that exact body. An inline synthetic body only
proves the first, and risks reproducing the defect inexactly.

What each version is for:

| version | what it demonstrates |
|---|---|
| pipeline 1.0.0 – 1.0.3 | a `map-items` whose source does not resolve; a lane write the package never installed; a ref-shaped token escaping the platform pattern |
| pipeline 1.0.3 | the body with an unresolvable model ref |
| pipeline 1.0.4 | the fix for all of the above, so each guard can show a clean pass as well as a catch |
| suite 1.0.0 – 1.0.3 | a package entry whose range floor was left behind as the pipeline moved; the frozen-resolution trap |
| suite 1.0.4 | the package release that repaired it |
