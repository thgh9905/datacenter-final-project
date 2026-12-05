# OffloadSpotter

An adaptive local/cloud object detection service. For each photo, the client
estimates whether running YOLOv8n on the local computer or on worker VMs in
Google Cloud will produce a result sooner (including network upload time) and
sends the photo to the faster option. Every photo and its detected objects end
up in one website that can be browsed and searched by object.

ECEN 5253 final project · Thomas Ghirmatsion · individual project

## Datacenter technologies used

| Technology | Service | Where in the code |
|---|---|---|
| Virtual machines | Google Compute Engine | One VM runs the Flask server; worker VMs run `worker/worker.py` |
| Storage service | Google Cloud Storage | `shared/storage.py`: photos, thumbnails, JSON results |
| Database | Google Firestore | `shared/database.py`: one record per photo (status, labels, timings) |
| Message queue | Google Pub/Sub | `server/flask_app.py` publishes jobs; `worker/worker.py` pulls them |
| RPC/API interface | REST API (Flask) | `server/flask_app.py`; called by `client/client.py` and `client/decision.py` |

## Project layout

```
.
├── .env.example          template for your settings (copy to .env)
├── requirements.txt      Python packages
├── shared/               used by the client, server, and workers
│   ├── config.py         reads settings from .env
│   ├── detect.py         YOLOv8n detection, JSON at 3 detail levels, thumbnails
│   ├── storage.py        Cloud Storage uploads and downloads
│   └── database.py       Firestore records and queries
├── server/               runs on the web server VM
│   ├── flask_app.py      REST API + website
│   └── templates/        index.html, photo.html, style.css
├── worker/
│   └── worker.py         pulls jobs from Pub/Sub, runs detection, saves results
└── client/               runs on the local computer
    ├── client.py         processes a folder of photos; logs timings to runs/*.csv
    └── decision.py       chooses local or cloud for each photo
```

Run every command below from the project's top folder (the one containing
`requirements.txt`), and always start programs with `python -m ...`. Running a
file directly (for example `python client/client.py`) fails with
`No module named 'shared'`.

## Requirements

- Linux or macOS, Python 3.10 or newer
- The Google Cloud CLI (`gcloud`), logged in to a project with billing enabled
  (on Ubuntu: `sudo snap install google-cloud-cli --classic`)

## 1. Install

```bash
python3 -m venv venv                                                         # create a private Python environment
source venv/bin/activate                                                     # turn it on (needed in every new terminal)
pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu   # CPU-only PyTorch (avoids a multi-GB GPU download)
pip install -r requirements.txt                                              # everything else, including YOLO
```

## 2. Set up Google Cloud (one time)

```bash
gcloud auth login                                                            # log the gcloud command in
gcloud config set project YOUR_PROJECT_ID                                    # choose your project
gcloud auth application-default login                                        # let the Python code use your account
gcloud auth application-default set-quota-project YOUR_PROJECT_ID            # bill API calls to the same project
gcloud services enable storage.googleapis.com pubsub.googleapis.com firestore.googleapis.com compute.googleapis.com   # turn on the 4 services
gcloud storage buckets create gs://YOUR_BUCKET_NAME --location=us-west3      # photo storage (bucket names are global; pick a unique one)
gcloud firestore databases create --location=us-west3                       # the database (Native mode)
gcloud pubsub topics create jobs                                             # the job queue
gcloud pubsub subscriptions create jobs-sub --topic=jobs --ack-deadline=60  # where workers pull jobs
```

Then create `.env` from the template and fill in your project ID and bucket name:

```bash
cp .env.example .env                                                         # copy the template
nano .env                                                                    # set GCP_PROJECT and GCS_BUCKET (no quotes, no spaces)
```

## 3. Get test photos

The experiments use COCO128 (the first 128 images of COCO's 2017 training set),
sorted into simple scenes (1–2 objects) and busy scenes (8+ objects):

```bash
curl -L https://github.com/ultralytics/assets/releases/download/v0.0.0/coco128.zip -o coco128.zip   # about 7 MB
unzip -q coco128.zip                                                         # creates coco128/
mkdir -p photos/all                                                          # the folder the client reads
for label in coco128/labels/train2017/*.txt; do                              # one label file per image
  count=$(wc -l < "$label")                                                  # number of objects in the image
  image=coco128/images/train2017/$(basename "$label" .txt).jpg              # the matching photo
  if [ "$count" -le 2 ]; then cp "$image" photos/all/simple_$(basename "$image") 2>/dev/null; fi   # simple scene
  if [ "$count" -ge 8 ]; then cp "$image" photos/all/busy_$(basename "$image") 2>/dev/null; fi     # busy scene
done
mkdir -p photos/test && cp $(ls -d photos/all/* | head -4) photos/test/     # a 4-photo folder for quick checks
```

Any folder of `.jpg`/`.png` photos also works.

## 4. Quick checks (each piece alone)

```bash
python -m shared.detect photos/test/$(ls photos/test | head -1) --level detailed   # YOLO only; prints the JSON (first run downloads yolov8n.pt)
python -m shared.storage photos/test/$(ls photos/test | head -1)                   # uploads to the bucket and reads JSON back
python -m shared.database                                                          # writes a test record and searches it
python -c "from shared import database; database.get_collection().document('db-test').delete()"   # remove that test record so it can't affect timings
```

## 5. Run everything on one computer

Use three terminals. In each one, first run `source venv/bin/activate`.

```bash
python -m server.flask_app                     # terminal 1: server at http://127.0.0.1:8080
```

```bash
python -m worker.worker                        # terminal 2: wait for "listening on projects/.../jobs-sub"
```

```bash
python -m client.client photos/test --mode cloud   # terminal 3: every photo through the worker
python -m client.client photos/test --mode local   # every photo on this computer
python -m client.client photos/test --mode auto    # decision.py chooses for each photo
```

Open http://127.0.0.1:8080 to see the photo library. Each client line ends in
`done`, and the client prints where its CSV timing log was saved (`runs/...`).

## 6. Deploy to Google Cloud VMs

Stop any local worker first: it listens on the same subscription and would take
jobs away from the VM workers.

Create one server VM and two worker VMs, and open port 8080:

```bash
gcloud compute instances create web-server worker-1 worker-2 --zone=us-west3-a --machine-type=e2-standard-2 --boot-disk-size=20GB --image-family=debian-12 --image-project=debian-cloud --scopes=cloud-platform --tags=offload   # 3 VMs; cloud-platform lets them use the services
gcloud compute firewall-rules create allow-8080 --allow=tcp:8080 --target-tags=offload --source-ranges=0.0.0.0/0   # let browsers reach port 8080
```

Copy the project to each VM (`.env` is not in git, so this bundle carries it).
From the folder above the project:

```bash
tar czf project.tgz --exclude=venv --exclude=runs --exclude=__pycache__ --exclude='*.pt' --exclude=photos --exclude='coco128*' PROJECT_FOLDER   # code + .env only
for vm in web-server worker-1 worker-2; do gcloud compute scp project.tgz $vm:~ --zone=us-west3-a; done   # copy to all three VMs
```

**On each VM** (`gcloud compute ssh VM_NAME --zone=us-west3-a`):

```bash
tar xzf project.tgz && cd PROJECT_FOLDER                                     # unpack and enter the project
sudo apt update && sudo apt install -y python3-venv libgl1 libglib2.0-0     # Python environments + libraries YOLO needs
python3 -m venv venv && source venv/bin/activate                            # Python environment
```

**On `web-server`:**

```bash
pip install flask gunicorn google-cloud-storage google-cloud-firestore google-cloud-pubsub   # the server does not need YOLO
nohup gunicorn -w 2 --threads 4 -b 0.0.0.0:8080 server.flask_app:app > server.log 2>&1 &   # 2 processes x 4 threads, in the background
```

**On `worker-1` and `worker-2`:**

```bash
pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu && pip install -r requirements.txt   # CPU PyTorch, then the rest
nohup python -m worker.worker > worker.log 2>&1 &                            # start the worker in the background
tail -3 worker.log                                                           # should end with "listening on ..."
```

**From your computer:**

```bash
gcloud compute instances list                                                # note web-server's EXTERNAL_IP
export SERVER_URL=http://EXTERNAL_IP:8080                                    # client.py uses this as its server
python -m client.client photos/test --mode cloud                             # 4 photos through the VM workers
```

The website is at `http://EXTERNAL_IP:8080` (http, not https).

## 7. Reproducing the experiments

Use the same photos and detail level for every run. Each run writes its own CSV
in `runs/`.

```bash
python -m client.client photos/all --mode local --level detailed             # everything on this computer
python -m client.client photos/all --mode cloud --level detailed             # everything on the worker VMs
python -m client.client photos/all --mode auto --level detailed              # decision.py chooses
python -m client.client photos/all --mode auto --level detailed --threshold 0.5   # auto, biased toward the cloud
```

**Scaling (1 vs. 2 workers).** One client sends one photo at a time, so it can
keep only one worker busy. To load the queue, split the photos and run two
clients at the same time in two terminals:

```bash
mkdir -p photos/half1 photos/half2
ls photos/all | awk 'NR % 2 == 1' | xargs -I{} cp photos/all/{} photos/half1/   # odd-numbered photos
ls photos/all | awk 'NR % 2 == 0' | xargs -I{} cp photos/all/{} photos/half2/   # even-numbered photos
python -m client.client photos/half1 --mode cloud                            # terminal A
python -m client.client photos/half2 --mode cloud                            # terminal B, started at the same time
```

Run this once with both workers, and once after stopping one
(`pkill -f worker.worker` on `worker-2`).

**Crash test.** Start a `--mode cloud` run, then on a worker VM run
`pkill -f worker.worker` while a job is in progress, and start the worker again.
The worker acknowledges a job only after saving its results, so Pub/Sub makes the
unfinished job available again and the next free worker processes it. The photo
appears once on the website.

## How the decision is made

For each photo, `client/decision.py` compares two estimates built from the last
20 finished jobs on each path:

```
local estimate = average YOLO time on this computer
cloud estimate = this photo's file size / measured upload speed
               + average wait from "upload finished" to "result ready"
choose cloud if  cloud estimate x threshold < local estimate   (threshold defaults to 1.0)
```

Until each path has 3 finished jobs, it alternates between them to calibrate.
Every 10th decision tries the other path, so its timings stay current.

## Troubleshooting

| Problem | Fix |
|---|---|
| `No module named 'shared'` | Run from the top folder, using `python -m ...` |
| `Missing settings: project_id` | `.env` is missing or not in the top folder |
| `DefaultCredentialsError` | Run `gcloud auth application-default login` |
| `404 ... not found` (topic, subscription or database) | Create it with the commands in step 2 |
| `403 PermissionDenied` on a VM | The VM needs `--scopes=cloud-platform`; or give the Compute Engine default service account the Storage Object Admin, Pub/Sub Editor and Cloud Datastore User roles |
| `libGL.so.1: cannot open shared object file` | `sudo apt install -y libgl1 libglib2.0-0` |
| Cloud photos stay "queued" | No worker is running: check `worker.log` on the worker VMs |
| Website does not load | Use `http://`, check the `allow-8080` firewall rule, and check `server.log` |

## Clean up

```bash
gcloud compute instances delete web-server worker-1 worker-2 --zone=us-west3-a   # delete the VMs (they cost money while running)
gcloud compute firewall-rules delete allow-8080                                  # remove the firewall rule
```