# ONNX Runtime Base

ONNX Runtime + numpy + Pillow on the Lambda Python 3.13 base, with deterministic thread sizing and the shared node middleware on the task-root import path. Pillow is the JPEG decoder and the LANCZOS resampler the calibrated preprocessing needs; without it the inference image can load a model and cannot read an input. Contains no model and no handler.
