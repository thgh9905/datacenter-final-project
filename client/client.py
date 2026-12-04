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

csv_columns = ["photo", "image_id", "mode", "chosen", "reason", "est_local_ms", "result_ms", "total_ms", "upload_ms", "wait_ms", "processing_ms", "queue_ms", "file_size", "status", "labels", ]

def time_elapsed_since(start_time):
    return round((time.perf_counter - start_time) * 1000)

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
    time_elapsed = time_elapsed_since(start)
