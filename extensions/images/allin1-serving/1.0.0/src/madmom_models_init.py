"""madmom's model files, deliberately not shipped (allin1-serving 1.0.2).

madmom's ``models`` package is a git submodule (CPJKU/madmom_models) whose files are
licensed CC BY-NC-SA 4.0, outside ALLOWED_LICENSES. allin1 uses madmom's DBN downbeat
tracker and signal processing, neither of which reads a model file, so this empty package
replaces the submodule. madmom imports model paths lazily inside its RNN/CNN processors;
using one fails here instead of silently loading non-commercial weights.
"""


def __getattr__(name: str):
    raise ImportError(
        f"madmom.models.{name} is not available: madmom's model files (CC BY-NC-SA 4.0) "
        "are not shipped in this image"
    )
