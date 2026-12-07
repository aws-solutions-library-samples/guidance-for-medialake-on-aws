# Strands Decider Inference

Serving image for the Models Service `decide` capability: the Strands Decider 2B
(Qwen3.5-2B-Base + hobson-v21 LoRA + pointer head), exported to 8-bit ONNX by the
`decider-onnx-q8` recipe and run on ONNX Runtime on Lambda. A port of the upstream
`strands-decider` engine (prompting, question-first windowing, pointer-head readout, Qwen2-VL
image preprocessing, M-RoPE, shared-prefix cache); parity against upstream on 26 text and image
cases: worst max|Δp| 0.0158, no answer flips. The bundle (~3.8 GB) is fetched and verified from
the content bucket on cold start.
