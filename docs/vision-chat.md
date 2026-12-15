# Vision chat

Ask a local multimodal GGUF about a picture. llama-server loads an **mmproj** projector that you already have. Nothing is downloaded, and there is no cloud fallback.

Checked 2026-12-15: the pinned llama.cpp builds already support this, so they were **not** bumped.

| Edition | Pin | What the pin already has |
|---|---|---|
| Arch | `.ci/options.ini` `b12374` (`9183a552e5fdcbdb5243f187f3a63204eca7dba9`) | `llama-server --mmproj FILE`, `--no-mmproj`, and OpenAI `image_url` data URLs. The server build links `mtmd`. |
| Debian and Pi | `debian-edition/versions.env` `b12375` (`9d25e0014c4b4b316873c01f4938c0e3c687287d`) | The same flags and the same `mtmd` link. |

`--mmproj-url` and `-hf` can fetch a projector. VictorLinux never passes them.

## What you do

1. Put the chat GGUF and, if you have one, its `*mmproj*.gguf` on a drive you already own.
2. Select the chat model. Leave the projector on **Automatic** to use the one file sitting next to the model. If several sit there, a name that matches the model (ignoring quantisation tags such as `Q4_K_M`) is used. If two names match equally, vision stays off until you pick a file. **Off** forces text only.
3. Start the model. The status line says whether vision is on. If the loaded model has no projector, chat still works and says: this model has no vision support.
4. Attach a PNG, JPEG, WEBP or GIF (at most 4, 8 MiB each).

| | Arch | Debian |
|---|---|---|
| Where | Control Center → **Chat**, on `127.0.0.1` only | Tk **Chat** tab, or `victor-ctl chats send "question" --image /path/to/picture.png` |
| Paste | Paste a picture into the message box | Not available. This Tk window has no image-clipboard reader. Use **Attach image**, or paste in the Arch web Control Center. |
| Projector | Models → Vision projector | Models → the mmproj field (`empty`, `off`, or a full path) |

Pictures in the encrypted vault are stored with the message. Markdown and JSON export leave the bytes out and say how many images were omitted.

## Phone apps

The optional API stays authenticated. `POST /v1/chat/completions` accepts OpenAI `image_url` parts only as `data:image/png|jpeg|jpg|webp|gif;base64,...`, and only while the running model was started with an mmproj. `http:`, `https:`, `file:` and filesystem paths are refused, so llama-server is not asked to fetch or open them. The Ollama-compatible `/api/chat` route does not take pictures; use `/v1/chat/completions`.

`/victor/capabilities` reports `vision` as `enabled` or `not_loaded`.

## What was exercised

Unit tests in `tests/test_vision.py` and `debian-edition/tests/test_logic.py` mock llama-server. They cover sibling selection, the data-URL rules, the gateway, and the Arch chat API. No ISO was built for this change, and it has not been tried on a physical machine or with a real multimodal GGUF.
