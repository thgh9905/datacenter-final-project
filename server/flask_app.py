import json
import mimetypes
import os
import re
import tempfile
import uuid
from pathlib import Path
from flask import Flask, Response, abort, jsonify, render_template, request
from shared import config, database, storage

from google.api_core.exceptions import NotFound
from google.cloud import pubsub_v1

detail_levels = ("basic", "standard", "detailed")
processed_on_options = ("local", "cloud")
allowed_extensions = {".jpg", ".jpeg", ".png"}
id_characters = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

app = Flask(__name__)

app.config["MAX_CONTENT_LENGTH"] = 20 * 1024 * 1024

publisher = None

def get_publisher():
    global publisher
    if publisher is None: # if not connected yet
        config.require("project_id", "jobs_topic") 
        publisher = pubsub_v1.PublisherClient()  # log in using the gcloud credentials
    return publisher 

def publish_job(image_id, photo_name, detail_level):  # put one cloud job on the queue
    publisher = get_publisher()  # the Pub/Sub connection
    topic = publisher.topic_path(config.project_id, config.jobs_topic)
    message = {"image_id": image_id, "photo": photo_name, "detail_level": detail_level}  # worker message
    data = json.dumps(message).encode("utf-8")  # Pub/Sub sends bytes, so we gotta convert it
    future = publisher.publish(topic, data)  # send it
    return future.result(timeout=30)

def error(message, status=400):  # JSON error reply for the client
    return jsonify({"error": message}), status

def check_id(image_id): 
    if not id_characters.match(image_id):  # if there's anything other than letters, digits, _ and -?
        # return error("", 404)
        abort(404)

# API Paths

@app.post("/api/images")  # the client uploads a photo here

def upload_image():  # handles both the local path and the cloud path
    photo = request.files.get("photo")  # the photo file from the upload form
    if photo is None or not photo.filename:  # nothing sent?
        return error("photo is required")  # tell the client what's wrong
    extension = Path(photo.filename).suffix.lower()  # e.g. ".jpg"
    if extension not in allowed_extensions:  # edge case
        return error(f"photo must be one of {sorted(allowed_extensions)}")

    detail_level = request.form.get("detail_level", "standard")
    processed_on = request.form.get("processed_on", "cloud") 
    
    if detail_level not in detail_levels:  #edge case
        return error(f"detail_level must be one of {detail_levels}")  # say which values are allowed
    if processed_on not in processed_on_options:  #edge case 
        return error(f"processed_on must be one of {processed_on_options}")  # say which values are allowed

    image_id = request.form.get("image_id") or uuid.uuid4().hex[:12]  # the local client sends its own ID, if not, make one
    if not id_characters.match(image_id):  #edge case
        return error("image_id may only use letters, digits, _ and -")

    result = None
    if processed_on == "local":  # the local path must include the client's result
        try:  # the result arrives as JSON text in a form field
            result = json.loads(request.form["result"]) 
        except (KeyError, ValueError):  # missing, or not valid JSON
            return error("local uploads need a valid 'result' JSON field")
        result["image_id"] = image_id  # make sure the JSON and the record use the same ID

    with tempfile.TemporaryDirectory() as folder:  # temp folder
        photo_path = Path(folder) / f"photo{extension}"  # where to save the upload
        photo.save(photo_path)  # write the uploaded photo to disk
        file_size = os.path.getsize(photo_path) 
        thumbnail_path = None  # no thumbnail unless the client sent one
        thumbnail = request.files.get("thumbnail")  # the local client makes the thumbnail itself
        if processed_on == "local" and thumbnail and thumbnail.filename:  # did it send one?
            thumbnail_path = Path(folder) / "thumbnail.jpg"  # where to save it
            thumbnail.save(thumbnail_path)  # write it to disk
        names = storage.upload_photo_set(image_id, photo_path, thumbnail_path, result)  # upload everything to Cloud Storage

    if processed_on == "local": # if processed locally
        database.create_photo(image_id, names["photo"], detail_level, status="processing", file_size=file_size)  # make the record
        database.mark_done(image_id, result, names)  # and immediately store the finished result
        return jsonify({"image_id": image_id, "status": "done", **names}), 201  # 201 is the created message

    database.create_photo(image_id, names["photo"], detail_level, status="queued", file_size=file_size)  # the cloud
    try:  # if it works
        publish_job(image_id, names["photo"], detail_level)  # put the job on the queue for a worker
    except Exception as exc:
        database.mark_failed(image_id, f"could not queue job: {exc}") # mark the job as failed
        return error("could not queue the job", 502)  # 502 is a failed message
    return jsonify({"image_id": image_id, "status": "queued", **names}), 202 # 202 is the accept message


@app.get("/api/images/<image_id>")  # the client polls here until a cloud job is done
def get_image(image_id):
    check_id(image_id)
    record = database.get_photo(image_id)  # read it from Firestore
    if record is None:  # no such photo?
        return error("no such image", 404)  # 404 is the not found error code
    return jsonify(record)


@app.post("/api/images/<image_id>/timings")  # the client reports how long its upload took
def add_timing(image_id):
    check_id(image_id)
    if database.get_photo(image_id) is None:  # edge case, if there's no photo
        return error("no such image", 404)
    data = request.get_json(silent=True) or {}  # the JSON body
    allowed = {key: data[key] for key in ("upload_ms", "queue_ms", "wait_ms") if isinstance(data.get(key), (int, float))}  # only keep known fields
    if not allowed:  # if there's nothing usable sent
        return error("send upload_ms and/or queue_ms as numbers") 
    database.update_photo(image_id, **allowed)  # save them on the record
    return jsonify({"image_id": image_id, **allowed})
    


@app.get("/api/timings")  # the decision engine asks for recent timings here
def get_timing():
    processed_on = request.args.get("processed_on", "local")
    if processed_on not in processed_on_options:
        return error(f"processed_on must be one of {processed_on_options}")
    limit = min(max(request.args.get("limit", 20, type=int), 1), 100) 
    return jsonify(database.recent_timings(processed_on, limit))


# Website paths

@app.get("/")  # the home page

def index():  # list photos, or search them with ?label=dog
    label = request.args.get("label", "").strip().lower()  # the search word, if any (YOLO labels are lowercase)
    photos = database.find_photos_with_label(label) if label else database.list_photos()  # search, or just the newest
    return render_template("index.html", photos=photos, label=label)  # fill in the page template


@app.get("/photos/<image_id>")  # one photo's page

def photo_page(image_id):  # show the photo with its detected objects
    check_id(image_id)
    record = database.get_photo(image_id) 
    if record is None:  # if there's no photo
        abort(404) 
    result = None 
    if record.get("result"):  # if there's a json in the bucket
        try:  # the file might be missing
            result = storage.download_json(record["result"])  # fetch it, to show boxes and relations
        except NotFound:  # if not
            result = None 
    return render_template("photo.html", photo=record, result=result)  # fill in the page template


def send_from_bucket(blob_name):  # reply with a file straight from Cloud Storage
    if not blob_name: 
        abort(404) 
    try:
        data = storage.download_bytes(blob_name)  # fetch it into memory
    except NotFound:  # it there isn't a file in that bucket
        abort(404) 
    mimetype = mimetypes.guess_type(blob_name)[0] or "application/octet-stream"  # e.g. "image/jpeg"
    return Response(data, mimetype=mimetype, headers={"Cache-Control": "public, max-age=3600"})  # let browsers keep it in the cache for an hour



@app.get("/photos/<image_id>/thumbnail")  # thumbnail

def photo_thumbnail(image_id):  # serve the thumbnail
    check_id(image_id)
    record = database.get_photo(image_id) or {}  # its record
    return send_from_bucket(record.get("thumbnail"))  


@app.get("/photos/<image_id>/original")  # the full size photo

def photo_full(image_id):  # serve the full photo
    check_id(image_id) 
    record = database.get_photo(image_id) or {}  # its record
    return send_from_bucket(record.get("photo"))  


@app.get("/photos/<image_id>/json")  # the jsons

def photo_json(image_id):  # serve the JSON file
    check_id(image_id)
    record = database.get_photo(image_id) or {}  # its record
    return send_from_bucket(record.get("result"))  # results/<id>.json



if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8080, debug=True)  # Flask's test server