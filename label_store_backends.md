# Label-store upload backends

Captured JPEGs under `frames/pending/` are uploaded through a small **adapter interface** (`FrameUploader` in `upload_base.py`). The pipeline stays the same; only the adapter changes with **`label_source.url`** (URI scheme).

## Built-in: Roboflow (reference + production)

The Roboflow adapter is **shipped with this repo** on purpose:

- It is a **reference implementation** of the interface (read `roboflow_uploader.py` when building your own backend).
- If you use Roboflow, you can **run it as-is** — no extra Python; use `local/config.example.yaml` and credentials as documented in the README.

| Scheme | Module | Config |
|--------|--------|--------|
| `roboflow://…` | `roboflow_uploader.py` | `label_source.url`, `label_source.token`, `roboflow.*` |

Turn upload off with `upload.enabled: false`, or (legacy) `roboflow.enabled: false` when the `upload` section is omitted.

## Add another storage

Implement the same contract and register your scheme. The capture pipeline does not need to change.

1. Subclass **`FrameUploader`** and implement `backend_name()`, `describe_target()`, and `upload_file(path)`.
   - Raise **`UploadError(message, retryable=True|False)`**; retries and moving files to `uploaded/` / `failed/` are handled in the base class.

2. Add a factory with signature  
   `(config: Config, session_start: str, behavior: UploadBehavior) -> FrameUploader`  
   and register it:

   ```python
   from upload_factory import register_uploader

   register_uploader("mybackend", build_my_backend_uploader)
   ```

   - **Without forking core**: copy `local/plugins.example.py` → `local/plugins.py` and call `register_uploader` there (loaded automatically at startup).
   - **In-tree backend**: register next to Roboflow in `upload_factory._register_builtin_backends`.

3. Document a URL form, e.g. `mybackend://bucket/prefix`, and load secrets from `local/credentials.yaml`.

4. Add backend-specific YAML in `config.py` (mirror the `roboflow:` section).

`run_pipeline.py` does not need changes if you register the scheme and extend config loading.