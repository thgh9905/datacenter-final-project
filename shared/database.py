from google.cloud import firestore
from google.cloud.firestore_v1.base_query import FieldFilter

from shared import config

photo_statuses = ("queued", "processing", "done", "failed")

client = None

def get_collection():  # connect to Firestore and return our "photos" collection
    global client  # change the variable above instead of making a local one
    if client is None:  # not connected yet?
        config.require("project_id")  # clear error if the project ID is missing
        client = firestore.Client(project=config.project_id)  # log in using your gcloud credentials (or the VM's)
    return client.collection(config.photo_collection)


def create_photo(image_id, photo_name, detail_level, status="queued", **extra):  # make (or reset) the record for a new photo
    if status not in photo_statuses:
        raise ValueError(f"status must be one of {photo_statuses}")
    record = {
        "image_id": image_id,
        "photo": photo_name,  # bucket name of the original, e.g. "photos/a1b2c3.jpg"
        "detail_level": detail_level,  # basic, standard, or detailed
        "status": status,  # where the photo is in its life
        "labels": [],  # filled in when detection finishes; empty until then
        "created_at": firestore.SERVER_TIMESTAMP,  # Firestore fills in the current time on its side
        **extra,  # anything else the caller passes
    }
    get_collection().document(image_id).set(record)  # write it; same ID = same record, so no duplicates
    return record 


def update_photo(image_id, **fields):  # change some fields of a record, leave the rest alone
    if "status" in fields and fields["status"] not in photo_statuses:  # check the status if one was given
        raise ValueError(f"status must be one of {photo_statuses}")  # stop with a clear message
    fields["updated_at"] = firestore.SERVER_TIMESTAMP  # remember when it last changed
    get_collection().document(image_id).set(fields, merge=True)  # merge=True updates only these fields (and works even if the record is new)


def mark_done(image_id, result, names, **timings):  # store detect.py's result when a photo finishes
    update_photo(  # one write with everything the website and decision engine need
        image_id, 
        status="done",  # mark it here
        processed_on=result["processed_on"],  # "local" or "cloud"
        processing_ms=result["processing_ms"],  # how long YOLO took
        labels=result["labels"],
        object_counts=result["object_counts"],
        result=names.get("result"), 
        thumbnail=names.get("thumbnail"), 
        finished_at=firestore.SERVER_TIMESTAMP,
        **timings,  # optional extra timings
    )


def mark_failed(image_id, error):  # record that processing went wrong
    update_photo(image_id, status="failed", error=str(error)[:500])

def get_photo(image_id):  # read one record
    snapshot = get_collection().document(image_id).get()  # fetch it from Firestore
    return snapshot.to_dict() if snapshot.exists else None

def is_done(image_id):  # has this photo already finished?
    record = get_photo(image_id)
    return record is not None and record.get("status") == "done"

def list_photos(limit=50):  # newest photos first, for the website's main page
    query = get_collection().order_by("created_at", direction=firestore.Query.DESCENDING).limit(limit)  # sort newest first
    return [snapshot.to_dict() for snapshot in query.stream()]  # run the query and turn each result into a dictionary

def find_photos_with_label(label, limit=50):  # search: every photo containing an object
    query = get_collection().where(filter=FieldFilter("labels", "array_contains", label)).limit(limit)  # "labels" list must contain this label
    photos = [snapshot.to_dict() for snapshot in query.stream()]  # run the query
    return sorted(photos, key=lambda p: str(p.get("created_at", "")), reverse=True)  # newest first, sorted here so Firestore needs no extra index


def recent_timings(processed_on, limit=20):  # recent finished jobs from one path, for the decision engine
    query = get_collection().order_by("finished_at", direction=firestore.Query.DESCENDING).limit(limit * 5)  # newest finished jobs from either path
    timings = [] 
    for snapshot in query.stream():  # look through them, newest first
        record = snapshot.to_dict()  # the record as a dictionary
        if record.get("status") == "done" and record.get("processed_on") == processed_on:  # keep only finished ones from the path we asked about
            timings.append({key: record.get(key) for key in ("processing_ms", "upload_ms", "queue_ms", "wait_ms", "file_size")})  # just the timing fields
        if len(timings) == limit:  # have enough of them
            break 
    return timings


if __name__ == "__main__":
    create_photo("db-test", "photos/db-test.jpg", "basic")  # make a test record
    fake_result = {"processed_on": "local", "processing_ms": 123, "labels": ["dog"], "object_counts": {"dog": 1}}  # pretend detect.py output
    mark_done("db-test", fake_result, {"result": "results/db-test.json"})  # pretend it finished
    print("Record:", get_photo("db-test"))  # read it back
    print("Photos with a dog:", [p["image_id"] for p in find_photos_with_label("dog")])  # try the search
    print("Recent local timings:", recent_timings("local"))  # try the decision-engine query