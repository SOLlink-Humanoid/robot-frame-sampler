# Label-store upload backends

Captured JPEGs under `frames/pending/` are uploaded by a **`FrameUploader`** (`upload_base.py`). The pipeline picks the implementation from **`label_source.url`** (URI scheme).

| Scheme | Module | Config |
|--------|--------|--------|
| `roboflow://…` | `roboflow_uploader.py` | `label_source.url`, `label_source.token`, `roboflow.*` |

Turn upload off with `upload.enabled: false`, or (legacy) `roboflow.enabled: false` when the `upload` section is omitted.

## Add another storage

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
   - **In-tree backend**: same as Roboflow — register inside `upload_factory._register_builtin_backends`.

3. Document a URL form, e.g. `mybackend://bucket/prefix`, and load any secrets from `local/credentials.yaml`.

4. Add backend-specific YAML under a dedicated section in `config.py` (mirror `roboflow:`).

`run_pipeline.py` does not need changes if you register the scheme and extend config loading.