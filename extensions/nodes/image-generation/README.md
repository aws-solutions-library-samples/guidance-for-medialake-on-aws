# Image Generation

Generates one image from a text prompt with an image model from the Models Service (an
alias or an onboarded provider model). The Models Service holds the provider
credentials and applies tenant policy and cost tracking. The image is saved as an
artifact of the step.

## Inline or asynchronous

- **Inline** (default): the step waits for the image, up to about 80 seconds. Most
  image models finish well inside that, since the Models Service already waits up to
  a minute for the provider.
- **Asynchronous**: for models that can take longer, such as queued
  providers or high-reasoning image models. The step queues the job and emits
  **Job Handle**; wire it into **Wait for Async Job**, then place Image Generation
  again after the wait. The second instance reads the finished job and saves the
  image:

  ```
  Image Generation (Asynchronous on) → Wait for Async Job → Image Generation → …
  ```

  The pipeline waits for as long as the job runs, without the step timing out.

Prompt variables (`{{path.to.value}}`) are filled from the upstream data.
