# OffloadSpotter

**Team Members:** Thomas Ghirmatsion (Individual Project)

OffloadSpotter is a service that can detect objects in a user’s photo that’s processed either locally, or by workers in Google Cloud VMs, which is determined automatically by which option the client predicts will finish sooner. Every photo processed, and its results, ends up in a website, which acts as a library where the user can browse and search for photos and see which objects are found in each one.  

## What you need:

- Python 3.10+
- The Google Cloud CLI (`gcloud`)
  - (on Ubuntu: `sudo snap install google-cloud-cli --classic`)

## 1. Install
Run every command below from the project's root directory.
```bash
python3 -m venv venv                                                         # create a private Python environment
source venv/bin/activate                                                     # turn it on (needed in every new terminal)
pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu   # CPU-only PyTorch (avoids a multi-GB GPU download)
pip install -r requirements.txt                                              # everything else, including YOLO
```

## 2. Set up Google Cloud (you only need to do this once)

```bash
gcloud auth login                                                          
gcloud config set project YOUR_PROJECT_ID                                    
gcloud auth application-default login                                       
gcloud auth application-default set-quota-project YOUR_PROJECT_ID            # I had to bill the API calls to the same project
gcloud services enable storage.googleapis.com pubsub.googleapis.com firestore.googleapis.com compute.googleapis.com   # Enable the 4 services needed
gcloud storage buckets create gs://YOUR_BUCKET_NAME --location=us-west3      # create the storage bucket, us-west3 is close to where I'm at
gcloud firestore databases create --location=us-west3                       # create the database
gcloud pubsub topics create jobs                                             # create the job queue
gcloud pubsub subscriptions create jobs-sub --topic=jobs --ack-deadline=60 
```

Then create `.env` from the template and fill in your project ID and bucket name:

```bash
cp .env.example .env                                                         # copy the example env file
nano .env                                                                    # you can use any text editor here, you just need to set values for GCP_PROJECT and GCS_BUCKET (no quotes, no spaces)
```

## 3. Get test photos

The experiments use COCO128 (the first 128 images of COCO's 2017 training set),
sorted into simple scenes (1–2 objects) and busy scenes (8+ objects):

```bash
curl -L https://github.com/ultralytics/assets/releases/download/v0.0.0/coco128.zip -o coco128.zip 
unzip -q coco128.zip                                                         
mkdir -p photos/all                                                          # the folder the client reads
for label in coco128/labels/train2017/*.txt; do                              # one label file per image
  count=$(wc -l < "$label")                                                  # count the number of objects in the image
  image=coco128/images/train2017/$(basename "$label" .txt).jpg              # the matching photos
  if [ "$count" -le 2 ]; then cp "$image" photos/all/simple_$(basename "$image") 2>/dev/null; fi   # simple scenes
  if [ "$count" -ge 8 ]; then cp "$image" photos/all/busy_$(basename "$image") 2>/dev/null; fi     # busy scenes
done
mkdir -p photos/test && cp $(ls -d photos/all/* | head -4) photos/test/     # a 4-photo folder for quick testing
```

Any folder containing `.jpg`/`.png` photos can also work.

## 4. Quick testing (each piece alone)

```bash
python -m shared.detect photos/test/$(ls photos/test | head -1) --level detailed   # YOLO only, prints the JSON (first run downloads yolov8n.pt)
python -m shared.storage photos/test/$(ls photos/test | head -1)                   # uploads to the bucket and reads JSON back
python -m shared.database                                                          # writes a test record and searches it
python -c "from shared import database; database.get_collection().document('db-test').delete()"   # removes that test record so it can't affect timings
```

## 5. Run everything on one computer

Use three terminals. In each one, first activate the virtual environment. Run `source venv/bin/activate`.

```bash
python -m server.flask_app                     # terminal 1: server at localhost http://127.0.0.1:8080
```

```bash
python -m worker.worker                        # terminal 2
```

```bash
python -m client.client photos/test --mode cloud   # terminal 3: every photo through the worker
python -m client.client photos/test --mode local   # every photo processed locally
python -m client.client photos/test --mode auto    # let the client (decision.py) choose where to process each photo
```

Open http://127.0.0.1:8080 (localhost) to see the photo library. Each client line ends in
`done`, and the client prints where its CSV timing log was saved (`runs/...`).

## 6. Deploy to Google Cloud VMs

Stop any local worker first: it listens on the same subscription and would take
jobs away from the VM workers.

Create one server VM and two worker VMs, and open port 8080:

```bash
gcloud compute instances create web-server worker-1 worker-2 --zone=us-west3-a --machine-type=e2-standard-2 --boot-disk-size=20GB --image-family=debian-12 --image-project=debian-cloud --scopes=cloud-platform --tags=offload   # 3 VMs, cloud-platform lets them use the services
gcloud compute firewall-rules create allow-8080 --allow=tcp:8080 --target-tags=offload --source-ranges=0.0.0.0/0   # firewall rule to open up port 8080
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
gcloud compute instances list                                                # take note of web-server's EXTERNAL_IP
export SERVER_URL=http://EXTERNAL_IP:8080                                    # client.py uses this as its server
python -m client.client photos/test --mode cloud                             # 4 photos through the VM workers
```

The website is at `http://EXTERNAL_IP:8080`.

## 7. Reproducing the experiments

Use the same photos and detail level for every run. Each run writes its own CSV
in `runs/`.

```bash
python -m client.client photos/all --mode local --level detailed             # everything on this computer
python -m client.client photos/all --mode cloud --level detailed             # everything on the worker VMs
python -m client.client photos/all --mode auto --level detailed              # decision.py chooses
python -m client.client photos/all --mode auto --level detailed --threshold 0.5   # auto, biased toward the cloud
```

**Scaling (1 vs. 2 workers).** One client can send only one photo at a time, so it can
keep only one worker busy. 
To load the queue, split the photos into two different folders and run two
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
Chooses cloud if  cloud estimate x threshold < local estimate   (threshold defaults to 1.0)
```

Until each path has 3 finished jobs, it alternates between them to calibrate.
Every 10th decision tries the other path, so its timings stay current.

## Clean things up and revert everything back

```bash
gcloud compute instances delete web-server worker-1 worker-2 --zone=us-west3-a   # delete the VMs (they cost money while running)
gcloud compute firewall-rules delete allow-8080                                  # remove the firewall rule
```