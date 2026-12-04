from sys import setrecursionlimit
import argparse
import csv
import json
import os
import tempfile
import time 
import uuid
import requests

from datetime import datetime
from pathlib import Path
from client import decision
from shared import detect

image_extensions = {".jpg", ".jpeg", ".png"} 
polling_interval = 0.2
polling_timeout = 300 # 5 minutes of waiting and getting nothing

csv_columns = ["photo", "image_id", "mode", "chosen", "reason", "est_local_ms", "est_cloud_ms", "result_ms", "total_ms", "upload_ms", "wait_ms", "processing_ms", "queue_ms", "file_size", "status", "labels", ]

def time_elapsed_since(start_time): # in miliseconds
    return round((time.perf_counter() - start_time) * 1000)

def find_photos_in(folder): # find every photo in that specified folder
    photos = []
    for path in Path(folder).iterdir():
        if path.suffix.lower() in image_extensions:
            photos.append(path)
    return sorted(photos)
    
def report_client_timings(server, image_id, **timings):
    requests.post(f"{server}/api/images/{image_id}/timings", json=timings, timeout=10).raise_for_status()
    
    
def run_locally(server, image_path, detail_level, model):
    image_id = uuid.uuid4().hex
    
    start = time.perf_counter()
    result = detect.detect_image(image_path, image_id, detail_level, "local", model)
    result_ms = time_elapsed_since(start)

    with tempfile.TemporaryDirectory() as folder: # temp folder, python deletes this temp folder after everything in the with block
        thumbnail_path = detect.make_thumbnail(image_path, Path(folder) / "thumbnail.jpg")
        upload_start = time.perf_counter() # start the timer for the upload
        with open(image_path, "rb") as photo, open(thumbnail_path, "rb") as thumbnail: # open both files for sending
            response = requests.post( # send the upload
                f"{server}/api/images", # the upload path in flask_app.py
                files={"photo": (image_path.name, photo), "thumbnail": ("thumbnail.jpg", thumbnail)}, 
                data={"processed_on": "local", "detail_level": detail_level,
                      "image_id": image_id, "result": json.dumps(result)}, 
                timeout=120,
            )
        upload_ms = time_elapsed_since(upload_start) # stop the timer
    response.raise_for_status() # raises an exception if the server replied with an error
    report_client_timings(server, image_id, upload_ms=upload_ms) # sends the upload time to the server

    return { # makes the CSV row
        "image_id": image_id, "result_ms": result_ms, "total_ms": time_elapsed_since(start), "upload_ms": upload_ms, "wait_ms": None, 
        "processing_ms": result["processing_ms"], "queue_ms": None, "status": "done", "labels": result["labels"], 
    }


def wait_until_finished(server, image_id):  # poll the server until a cloud job finishes or fails
    timeout = time.perf_counter() + polling_timeout  # when to give up
    while time.perf_counter() < timeout:  # while the timout hasn't passed
        response = requests.get(f"{server}/api/images/{image_id}", timeout=10)  # GET the photo's record
        response.raise_for_status()
        record = response.json()  # the record as a dictionary
        if record.get("status") in ("done", "failed"):  # if finished
            return record  # hand back the final record
        time.sleep(polling_interval)  # wait for however long polling_interval is
    return {"status": "timeout"}  # gets here if it fails


def run_cloud(server, photo_path, detail_level): # handles the photo on the cloud photo path
    start = time.perf_counter() # start the timer
    with open(photo_path, "rb") as photo: # open the photo for sending
        response = requests.post( # upload the photo
            f"{server}/api/images", # the upload path in flask_app.py
            files={"photo": (photo_path.name, photo)}, # the photo
            data={"processed_on": "cloud", "detail_level": detail_level},
            timeout=120,
        )
    upload_ms = time_elapsed_since(start) # stop the timer
    response.raise_for_status()
    image_id = response.json()["image_id"] # read the photo id from the server's reply
 
    wait_start = time.perf_counter() 
    record = wait_until_finished(server, image_id) # wait for a worker
    wait_ms = time_elapsed_since(wait_start)  # queue + worker download + detection + result upload + checking back
    elapsed = time_elapsed_since(start)  # result and library are ready at the same moment on this path

    if record.get("status") == "done":  # only report timings from jobs that finished
        report_client_timings(server, image_id, upload_ms=upload_ms, wait_ms=wait_ms)
    return {  # makes the CSV row
        "image_id": image_id, "result_ms": elapsed, "total_ms": elapsed, "upload_ms": upload_ms, "wait_ms": wait_ms,  # ID and times
        "processing_ms": record.get("processing_ms"), "queue_ms": record.get("queue_ms"),  # the worker's timings
        "status": record.get("status"), "labels": record.get("labels", []),  # outcome
    }

def main():
    parser = argparse.ArgumentParser(description="Process a folder of photos locally or in the cloud.")  # command-line 
    parser.add_argument("folder", help="folder of .jpg/.png photos")
    parser.add_argument("--server", default=os.environ.get("SERVER_URL", "http://127.0.0.1:8080"), help="Flask server URL")  # where the flask_app.py runs
    parser.add_argument("--mode", choices=["auto", "local", "cloud"], default="auto", help="force a path, or let decision.py choose")  # choose where it gets processed
    parser.add_argument("--level", choices=sorted(detect.detail_levels), default="standard", help="JSON detail level")  # detail level
    parser.add_argument("--threshold", type=float, default=1.0, help="above 1 favors local, below 1 favors cloud")  # threshold for favoring where to process the photo
    parser.add_argument("--weights", default=detect.default_model, help="YOLO weights for local detection")  # local model
    parser.add_argument("--csv", help="where to write the timing log (default: runs/<mode>-<time>.csv)")  # where to write the log file
    args = parser.parse_args()  # read the user input

    server = args.server.rstrip("/") # strip the / at the end of the path, so URLs don't have two of them
    photos = find_photos_in(args.folder)
    if not photos: # stop if the folder's empty
        raise SystemExit(f"No .jpg or .png photos in {args.folder}")
    if args.mode != "cloud": # if using local detection, load YOLO now, so the first photo isn't slowed down by it
        detect.load_model(args.weights)

    csv_path = Path(args.csv or f"runs/{args.mode}-{datetime.now():%Y%m%d-%H%M%S}.csv") # where the timing log goes
    csv_path.parent.mkdir(parents=True, exist_ok=True) # makes the folder if it doesn't already exist
    run_start = time.perf_counter() # start the timer
    counts = {"local": 0, "cloud": 0, "failed": 0}

    with open(csv_path, "w", newline="") as file: # opens the log file
        writer = csv.DictWriter(file, fieldnames=csv_columns) # turns dictionaries into CSV rows
        writer.writeheader() # writes the first row, the column names
        for number, photo_path in enumerate(photos, start=1):  # loops thrugh each photo, and "enumerate" gives a counter
            file_size = os.path.getsize(photo_path)
            if args.mode == "auto": # if the user didn't choose a mode, it decides it for them
                decided = decision.choose(server, file_size, args.threshold)
            else: #if the user forced a mode
                decided = {"choice": args.mode, "reason": "forced", "local_ms": None, "cloud_ms": None}
 
            row = {"photo": photo_path.name, "mode": args.mode, "chosen": decided["choice"], "reason": decided["reason"],  #Begin the csv row
                   "est_local_ms": decided["local_ms"], "est_cloud_ms": decided["cloud_ms"], "file_size": file_size}
            try: #process the photo
                if decided["choice"] == "local":  # run it locally
                    outcome = run_locally(server, photo_path, args.level, args.weights)
                else: # run it in the cloud
                    outcome = run_cloud(server, photo_path, args.level)
            except Exception as exc: # edge case
                outcome = {"status": f"error: {exc}"[:200], "labels": []}

            row.update(outcome)  # puts those results into the row
            row["labels"] = " ".join(row.get("labels") or []) 
            writer.writerow(row)  # writes the row
            file.flush()  # pushes it to disk immediately, in case of a crash
 
            if row["status"] == "done":  # increment into the local or cloud counter if processing is successful, or into the failed counter
                counts[decided["choice"]] += 1 
            else:
                counts["failed"] += 1
            print(f"[{number}/{len(photos)}] {photo_path.name}: {decided['choice']} ({decided['reason']}) " # show progress
                  f"{row.get('result_ms', '-')} ms, {row['status']}, {row['labels'] or 'no objects'}", flush=True)
 
    print(f"\nDone in {time_elapsed_since(run_start) / 1000:.1f} s: {counts['local']} local, " 
          f"{counts['cloud']} cloud, {counts['failed']} failed. Log: {csv_path}")

if __name__ == "__main__":
    main() 