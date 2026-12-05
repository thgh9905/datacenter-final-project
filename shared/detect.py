import json
import time
import argparse
from collections import Counter
from pathlib import Path
from PIL import Image

detail_levels = {"basic", "standard", "detailed"}
default_model = "yolov8n.pt"

minimum_confidence = 0.25
side_of_threshold = 0.05
max_relation_objects = 10

loaded_models = {}


def load_model(weights=default_model):
    if weights not in loaded_models: # if the model haven't been loaded yet
        from ultralytics import YOLO
        loaded_models[weights] = YOLO(weights) #load it into memory
        loaded_models[weights](Image.new("RGB", (640, 640)), verbose=False) # make a throwaway image to mitigate the issue of the first image being slow
    return loaded_models[weights]

def run_model(image_path, weights=default_model): #run model on one image
    model = load_model(weights)
    results = model(str(image_path), conf=minimum_confidence, verbose=False)
    result = results[0] #put in one image, we get one result back
    detections = []
    for box in result.boxes: # loop over every object YOLO found
        class_id = int(box.cls[0]) # number for every object type
        label = result.names[class_id] # turn that number into a name
        confidence = float(box.conf[0])
        x1, y1, x2, y2 = (round(v) for v in box.xyxy[0].tolist()) # box corners in pixels
        detections.append({ # append this object as a plain dictionary
            "label": label,  # what the object is
            "confidence": round(confidence, 3), 
            "box": [x1, y1, x2, y2],  # where the object is in the image
        })
    return detections

def middle_point(box): # grab the middle point of the object box
    x1, y1, x2, y2 = box
    return (x1 + x2) / 2, (y1 + y2) / 2

def describe_relations(objects, width, height):  # build sentences like "this object is left of this object"
    relations = [] # a list of sentences
    for i, a in enumerate(objects):  # take each object in turn as "a"
        for b in objects[i + 1:]:  # pair it with every object after it, so each pair is checked once
            ax, ay = middle_point(a["box"])  # center of object a
            bx, by = middle_point(b["box"])  # center of object b
            if bx - ax > side_of_threshold * width:  # b's center is clearly to the right of a's
                relations.append(f"{a['name']} is left of {b['name']}")  # so a is left of b
            elif ax - bx > side_of_threshold * width:  # a's center is clearly to the right of b's
                relations.append(f"{b['name']} is left of {a['name']}")  # so b is left of a
            if by - ay > side_of_threshold * height:  # b is clearly lower (in images, y grows downward)
                relations.append(f"{a['name']} is above {b['name']}")  # so a is above b
            elif ay - by > side_of_threshold * height:  # a is clearly lower than b
                relations.append(f"{b['name']} is above {a['name']}")  # so b is above a
    return relations


def build_result(image_id, detections, detail_level, width, height, processed_on, processing_ms, weights=default_model): #turns findings into a json for one detail level
    if detail_level not in detail_levels:  # edge case
        raise ValueError(f"detail_level must be one of {detail_levels}")  

    counts = Counter(d["label"] for d in detections)  # e.g. {"dog": 1, "chair": 2}
    result = {  # fields that EVERY detail level gets
        "image_id": image_id, 
        "processed_on": processed_on, 
        "detail_level": detail_level, 
        "processing_ms": processing_ms,  # how long detection took
        "labels": sorted(counts),  # labels in A-Z order, used for search ("photos with a dog")
        "object_counts": dict(counts),  # how many of each label
    } 

    if detail_level == "basic":  # basic level stops here
        return result 
    
    seen = Counter()  # counts each label as we give objects names
    objects = []  # list of objects
    for d in sorted(detections, key=lambda d: -d["confidence"]):  # go through objects, most confident first
        seen[d["label"]] += 1  # this is the Nth object with this label
        objects.append({"name": f"{d['label']} {seen[d['label']]}", **d})  # copy the detection and add its name
    result["objects"] = objects  # standard and detailed both list every object with its box

    if detail_level == "standard":  # standard level stops here
        return result  # labels, counts, and boxes
 
    result["image"] = {"width": width, "height": height}  # image size, so box positions make sense
    result["model"] = weights  # which model file did the detecting
    result["relations"] = describe_relations(objects[:max_relation_objects], width, height)  # where objects sit relative to each other
    return result


def make_thumbnail(image_path, thumbnail_path, max_size=256):  # save a small JPEG copy for the website
    with Image.open(image_path) as img:  # open the full-size image
        small = img.convert("RGB")  # JPEG can't store transparency, so convert (handles PNGs too)
        small.thumbnail((max_size, max_size))  # shrink it, keeping its shape, so the longest side is max_size
        small.save(thumbnail_path, "JPEG", quality=80)  # save as a compressed JPEG with 80% quality
    return thumbnail_path

def save_json(result, json_path):  # write the result dictionary to a .json file
    Path(json_path).write_text(json.dumps(result, indent=2)) 
    return json_path

def detect_image(image_path, image_id, detail_level="standard", processed_on="local", weights=default_model):
    with Image.open(image_path) as img:  # open the image just long enough to read its size
        width, height = img.size 
    load_model(weights)
    start = time.perf_counter()  # start the stopwatch
    detections = run_model(image_path, weights)  # the actual detection work
    processing_ms = round((time.perf_counter() - start) * 1000)  # stop the stopwatch and convert seconds to milliseconds
    return build_result(image_id, detections, detail_level, width, height, processed_on, processing_ms, weights)  # package everything into the JSON dictionary


if __name__ == "__main__": 
    parser = argparse.ArgumentParser(description="Detect objects in one image.")  # set up the command-line reader
    parser.add_argument("image", help="path to an image file") # image path argument
    parser.add_argument("--level", choices=detail_levels, default="standard", help="JSON detail level")  # detail level argument
    parser.add_argument("--weights", default=default_model, help="YOLO weights file")  # model argument
    args = parser.parse_args()  # read what the user typed
 
    image_id = Path(args.image).stem  # use the file name without its extension as a temporary ID
    result = detect_image(args.image, image_id, args.level, "local", args.weights)  # run detection
    print(json.dumps(result, indent=2))