import json
import mimetypes
import sys
from pathlib import Path

from google.cloud import storage

from shared import config 

bucket = None

def get_bucket():  # connect to our bucket, only once per program run
    global bucket  # we want to change the variable defined above, not make a new local one
    if bucket is None:  # not connected yet?
        config.require("project_id", "bucket_name")  # clear error if the settings are missing
        client = storage.Client(project=config.project_id)  # log in using your gcloud credentials (or the VM's)
        bucket = client.bucket(config.bucket_name)  # point at our bucket (doesn't download anything)
    return bucket

def photo_name(image_id, extension=".jpg"):  # where the original photo lives in the bucket
    return f"photos/{image_id}{extension.lower()}"

def thumbnail_name(image_id):  # where the thumbnail lives
    return f"thumbnails/{image_id}.jpg" 

def result_name(image_id):  # where the detection JSON lives
    return f"results/{image_id}.json"

def upload_file(local_path, blob_name):  # copy a file from this computer into the bucket
    content_type = mimetypes.guess_type(str(local_path))[0] or "application/octet-stream" 
    blob = get_bucket().blob(blob_name)  # a handle to that file name in the bucket
    blob.upload_from_filename(str(local_path), content_type=content_type)
    return blob_name

def upload_json(data, blob_name):  # save a dictionary straight to the bucket as a .json file
    text = json.dumps(data, indent=2)  # convert to readable JSON text
    get_bucket().blob(blob_name).upload_from_string(text, content_type="application/json")  # send it
    return blob_name

def download_file(blob_name, local_path):  # copy a file from the bucket onto this computer
    Path(local_path).parent.mkdir(parents=True, exist_ok=True)  # make the destination folder if it doesn't exist
    get_bucket().blob(blob_name).download_to_filename(str(local_path))  # fetch the file and save it
    return local_path  # tell the caller where it was saved

def download_bytes(blob_name):  # fetch a file into memory (the website uses this to show images)
    return get_bucket().blob(blob_name).download_as_bytes()  # the raw file contents

def download_json(blob_name):  # fetch a .json file and turn it back into a dictionary
    return json.loads(download_bytes(blob_name))

def exists(blob_name):  # check whether a file is already in the bucket
    return get_bucket().blob(blob_name).exists()

def upload_photo_set(image_id, photo_path, thumbnail_path=None, result=None):  # upload everything for one photo in one call
    names = {"photo": upload_file(photo_path, photo_name(image_id, Path(photo_path).suffix))}  # the original always goes up
    if thumbnail_path:  # if the thumbnail was made, upload it as well
        names["thumbnail"] = upload_file(thumbnail_path, thumbnail_name(image_id))
    if result:  # was the photo already processed locally, upload its json 
        names["result"] = upload_json(result, result_name(image_id))
    return names

if __name__ == "__main__":
    test_path = sys.argv[1]  # the photo you named on the command line
    names = upload_photo_set("storage-test", test_path, result={"hello": "world"})  # upload it with a tiny fake JSON
    print("Uploaded:", names)  # show where everything went
    print("JSON read back:", download_json(names["result"]))  # prove the round trip works