import json
import mimetypes
import os
import re
import tempfile
import uuid
from pathlib import Path
from flask import flask, response, abort, jsonify, render_template, request
from shared import config, database, storage

from google.api_core.exceptions import NotFound
from google.cloud import pubsub_v1

detail_levels = ("basic", "standard", "detailed")
processed_on = ("local", "cloud")
allowed_extensions = {".jpg", ".jpeg", ".png"}
id_characters = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

app = Flask(__name__)

app.config["MAX_CONTENT_LENGTH"] = 20 * 1024 * 1024