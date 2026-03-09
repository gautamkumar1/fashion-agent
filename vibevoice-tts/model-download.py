import os

from huggingface_hub import login, snapshot_download


def main() -> None:
    token = os.getenv("HF_TOKEN") or os.getenv("HUGGINGFACE_HUB_TOKEN")
    if token:
        login(token=token)

    repo_id = os.getenv("VIBEVOICE_REPO_ID", "microsoft/VibeVoice-Realtime-0.5B")
    local_dir = os.getenv("VIBEVOICE_MODEL_DIR", os.path.join(os.getcwd(), "vibevoice-model"))

    snapshot_download(
        repo_id=repo_id,
        local_dir=local_dir,
        local_dir_use_symlinks=False,
    )

    print(f"Model downloaded successfully to: {local_dir}")


if __name__ == "__main__":
    main()