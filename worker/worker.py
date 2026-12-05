import argparse
import json
import socket
import tempfile

from datetime import datetime, timezone
from pathlib import Path

from google.cloud import pubsub_v1

from shared import config, database, detect, storage

max_attempts = 3
worker_name = socket.gethostname()

def log(message): # print with the worker's name, so we know which worker it came from
    print(f"[{worker_name}] {message}", flush=True) 
    
def process_job(job, published_at, weights): # do the actual work for one photo
    image_id = job["image_id"] 
    photo_blob = job["photo"] # where the original is in the bucket
    detail_level = job.get("detail_level", "standard")

    queue_ms = round((datetime.now(timezone.utc) - published_at).total_seconds() * 1000) # time from publish until a worker picked it up
    database.update_photo(image_id, status="processing", worker=worker_name) # show on the website that work has started

    with tempfile.TemporaryDirectory() as folder: # temp folder
        photo_path = Path(folder) / Path(photo_blob).name 
        storage.download_file(photo_blob, photo_path) # download the photo from the bucket onto this VM
        result = detect.detect_image(photo_path, image_id, detail_level, "cloud", weights) # run YOLO and build the JSON
        thumbnail_path = detect.make_thumbnail(photo_path, Path(folder) / "thumbnail.jpg") # make the small copy for the website
        names = { 
            "result": storage.upload_json(result, storage.result_name(image_id)),  
            "thumbnail": storage.upload_file(thumbnail_path, storage.thumbnail_name(image_id)),  
        }

    database.mark_done(image_id, result, names, queue_ms=queue_ms) # store the result and timings,
    return result # returned back for logging

def handle_message(message, weights): # called by Pub/Sub for every message that arrives
    try: #handling the message part
        job = json.loads(message.data.decode("utf-8")) # decode the job from bytes
        image_id = job["image_id"]  
        job["photo"]  # where the photo is
        
    except (ValueError, KeyError) as exception: # if the message isn't a valid json
        log(f"bad message {message.message_id}: {exception}; discarding")
        message.ack() # remove it from the queue
        return

    if database.is_done(image_id): # if it's already finished (a redelivered message, or a duplicate), don't redo the work
        log(f"{image_id} already done; skipping") # record it
        message.ack() # remove the duplicate from the queue
        return


    try: #worker stuff
        result = process_job(job, message.publish_time, weights) # download, detect, upload, mark done
        message.ack() # ONLY now tell Pub/Sub the job is finished
        log(f"{image_id} done: {result['labels']} in {result['processing_ms']} ms") # record the outcome
        
    except Exception as exception: # if the worker failed
        record = database.get_photo(image_id) or {} # read how many times this photo has failed before
        attempts = record.get("attempts", 0) + 1 # increment the number of attempts
        database.update_photo(image_id, attempts=attempts) # remember the count across workers
        
        if attempts >= max_attempts: # if the worker failed too many times
            database.mark_failed(image_id, exception) # show the failed message on the website
            message.ack()  # stop retrying
            log(f"{image_id} failed {attempts} times; giving up: {exception}") # log it
        else: # try again
            database.update_photo(image_id, status="queued") # show it's waiting again
            message.nack() # put it back on the queue
            log(f"{image_id} failed (attempt {attempts}/{max_attempts}); retrying: {exception}") # log it
            

def main():
    parser = argparse.ArgumentParser(description="Pull detection jobs from Pub/Sub.") # set up the command-line
    parser.add_argument("--weights", default=detect.default_model, help="YOLO weights file") # optional model choice
    args = parser.parse_args() # read what the user typed into the command line
    
    config.require("project_id", "jobs_subscription", "bucket_name")
    detect.load_model(args.weights) # load the YOLO model
    storage.exists("warmup-check")  # making a throwaway so that the first photo doesn't take a longer time to process
    database.get_photo("warmup-check")
    
    subscriber = pubsub_v1.SubscriberClient() # creates the connection to pub/sub and logs in using google cloud credentials
    subscription = subscriber.subscription_path(config.project_id, config.jobs_subscription) # makes the subscription's full name
    flow_config = pubsub_v1.types.FlowControl(max_messages=1) # limits to one job at a time per worker
    
    listener = subscriber.subscribe( # listen onto the subscription
        subscription,
        callback = lambda message: handle_message(message, args.weights),
        flow_control = flow_config
    )
    log(f"listening on {subscription} with {args.weights}") 
    
    with subscriber:
        try:
            listener.result() # run this until stopped
            
        except KeyboardInterrupt: # ctrl c pressed 
            listener.cancel()
            listener.result()
            log("force stopped")
    
    
if __name__ == "__main__":
    main()