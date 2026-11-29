import os
from pathlib import Path

env_file = Path(__file__).resolve().parent.parent / ".env"

def load_env_file(path):  # copy settings from a .env file into the environment
    if not path.exists():
        return
    for line in path.read_text().splitlines():  # go through the file one line at a time
        line = line.strip()  # remove spaces and the newline at the ends
        if not line or line.startswith("#") or "=" not in line:  # skip blank lines, comments, and lines without "="
            continue  # move on to the next line
        key, value = line.split("=", 1)  # split at the FIRST "=" only, so values may contain "="
        os.environ.setdefault(key.strip(), value.strip())  # set it, unless a real environment variable already did

load_env_file(env_file)

project_id = os.environ.get("GCP_PROJECT", "")  # Google Cloud project ID
bucket_name = os.environ.get("GCS_BUCKET", "")  # the Cloud Storage bucket for photos, thumbnails, and JSON
jobs_topic = os.environ.get("PUBSUB_TOPIC", "jobs")  # Pub/Sub topic the API publishes cloud jobs to
jobs_subscription = os.environ.get("PUBSUB_SUBSCRIPTION", "jobs-sub")  # subscription the workers pull jobs from
photo_collection = os.environ.get("FIRESTORE_COLLECTION", "photos")  # Firestore collection holding one record per photo

def require(*names):  # stop early with a message if a needed setting is missing
    missing = [name for name in names if not globals().get(name)]
    if missing:
        raise RuntimeError(f"Missing settings: {', '.join(missing)}. Add them to {env_file}")