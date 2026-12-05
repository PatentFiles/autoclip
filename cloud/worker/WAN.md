# AutoClip’s Wan GPU worker

Use the regular worker for clipping and podcast editing. The GPU image handles `generate-video` and `animate-scene` through a private ComfyUI process. A generation lasts 1–20 seconds. Longer text requests generate multiple shots of up to five seconds. Scene animation keeps the soundtrack from the selected source prefix and fits the full frame into the chosen aspect ratio. The default weights run at roughly 480p internally and export up to a 720p landscape frame.

1. Build from the AutoClip repository root on a Linux x86-64 Docker host. Choose the registry path for your organization.

   ```bash
   docker build -f cloud/worker/Dockerfile.gpu -t YOUR_REGISTRY/autoclip-wan:v8 .
   docker push YOUR_REGISTRY/autoclip-wan:v8
   ```

2. Create a persistent RunPod network volume in a region that offers your chosen GPU. The two default 1.3B models share a text encoder and VAE and need about 14.1 GB of model storage. Leave additional room for resumable downloads. On a one-off Pod using the image with the volume mounted, set `WAN_MODELS_DIR` to the real volume path. For example, a Pod often mounts the volume at `/workspace`.

   ```bash
   WAN_MODELS_DIR=/workspace/autoclip/models python /opt/autoclip/wan.py prepare-models
   WAN_MODELS_DIR=/workspace/autoclip/models python /opt/autoclip/wan.py check-models
   ```

   Preparation downloads the official, revision-pinned files and verifies each SHA-256. The serverless worker checks file sizes and modification times against that verified manifest before rendering. Keep the model volume private. Prepare it once before accepting jobs and stop the preparation Pod when it finishes.

3. Attach the same volume to a queue-based Serverless endpoint using the GPU image. The serverless mount normally appears at `/runpod-volume`. Leave `WAN_MODELS_DIR=/runpod-volume/autoclip/models` unless your mount differs. Set `RUNPOD_GENERATION_ENDPOINT_ID` to this endpoint ID in the Supabase control-plane secrets. Configure the server's `SUPABASE_URL`, the worker hard timeout and RunPod execution timeout according to the cloud setup guide. Never put a Supabase service-role key in the GPU container. Submit media using expiring object URLs through the cloud control plane.

4. Start with zero active workers, one maximum worker and one concurrent request per worker. The starter 1.3B models are a practical fit for a 16–24 GB CUDA GPU. Run a three-second end-to-end acceptance render on your chosen hardware and record cold and warm render seconds before enabling paid plans. A per-job ComfyUI process listens only on loopback and stores customer inputs and outputs in a disposable directory. Within a multishot job the process and weights stay warm. The parent worker’s hard timeout covers the sidecar process too.

5. For higher capacity, set `WAN_TEXT_MODEL=wan22_ti2v_5b` or `WAN_SCENE_MODEL=wan-vace-14b` in both the preparation and serving environments, rerun preparation and benchmark the new GPU. The 14B model plus shared files needs approximately 41.7 GB on disk and a higher-VRAM GPU. Scale worker counts after measuring runtime, queue wait and unit cost.

[RunPod network volumes](https://docs.runpod.io/storage/network-volumes) · [PyTorch CUDA packages](https://pytorch.org/get-started/previous-versions/) · [ComfyUI](https://github.com/Comfy-Org/ComfyUI) · [Wan VACE](https://github.com/ali-vilab/VACE)
