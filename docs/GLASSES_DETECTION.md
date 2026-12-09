# Glasses detector

The backend bundles `glasses-shufflenet-v1.pth`, the `anyglasses` ShuffleNet V2
classifier from [Glasses Detector v1.0.0](https://github.com/mantasu/glasses-detector/releases/tag/v1.0.0).
The source asset is
[`classification_anyglasses_shufflenet_v2_x1_0.pth`](https://github.com/mantasu/glasses-detector/releases/download/v1.0.0/classification_anyglasses_shufflenet_v2_x1_0.pth).

- Author: Mantas Birškus.
- SHA-256: `d85091542fec29cb8a36596f4aaea62a6a1e4084720310ee3ffd2ce93de2d7ab`.
- Size: 5,203,508 bytes.
- Upstream license: MIT; notice included in `backend/licenses/glasses-detector-MIT.txt`
  and the deployable image. Upstream training-data credits are available in the
  [project credits](https://mantasu.github.io/glasses-detector/credits.html).

The adapter uses the existing Torch/Torchvision dependencies on CPU. It loads
only local, checksum-verified weights with `weights_only=True` and strict tensor
matching. No model is downloaded at startup or during an exam. Model initialization
is part of service readiness. Docker verifies the artifact checksum during build.

Preprocessing follows the upstream classifier: RGB input, PIL resize to 256×256,
ImageNet channel normalization, then sigmoid of the single output logit. The
service classifies the selected face crop, with an initial minimum size of 64×64.
It returns an unknown result when the crop is too small or the score is uncertain.

Local checks used the author's six demo images and an OpenCV sample without
glasses: five worn-glasses examples were positive; the head-top-glasses example
and the example without glasses were negative. This is a smoke check, not an
independent accuracy benchmark. Validate webcam distances, lighting, reflections,
rimless frames, sunglasses, occlusion and false positives on your intended users.
The model does not distinguish smart glasses from ordinary eyewear.

For settings and API fields, see [the integration contract](INTEGRATION.md#local-glasses-detection).
