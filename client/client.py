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



