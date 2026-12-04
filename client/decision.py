import requests

minimum_finished_jobs = 3
history_size = 20
decision_interval = 10

decisions_made = 0

def get_timings(server, processed_on):  # ask the server for recent timings from one path
    response = requests.get( 
        f"{server}/api/timings",  # the route in flask_app.py
        params={"processed_on": processed_on, "limit": history_size},  # added to the URL after "?"
        timeout=10,
    )
    response.raise_for_status()
    return response.json()


def average(values):  # the average of the numbers in a list, skipping missing ones
    numbers = []  # will hold only the real numbers
    for value in values:  # look at each value in turn
        if isinstance(value, (int, float)):  # is it a number? (None and text are skipped)
            numbers.append(value)  # keep it
    if not numbers:  # nothing left to average?
        return None  # None means "no data"
    return sum(numbers) / len(numbers)

def upload_speed(timings):  # calculate upload speed in bytes per millisecond
    total_bytes = 0
    total_ms = 0
    for timing in timings:  # look at each recent job
        file_size = timing.get("file_size")
        upload_ms = timing.get("upload_ms")
        if file_size and upload_ms: 
            total_bytes += file_size  # add its bytes to the total
            total_ms += upload_ms  # add its time to the total
    if total_ms == 0:
        return None
    return total_bytes / total_ms 

def choose(server, file_size, threshold=1.0):
    global decisions_made  # global changes the counter above instead of making a local one
    decisions_made += 1  # increment the number of decisions made
 
    local = get_timings(server, "local")  # recent local jobs
    cloud = get_timings(server, "cloud")  # recent cloud jobs
 
    if len(local) < minimum_finished_jobs or len(cloud) < minimum_finished_jobs:  # if there isn't enough history to estimate yet
        choice = "local" if len(local) <= len(cloud) else "cloud"  # try the path with fewer jobs, so both get measured
        return {"choice": choice, "reason": "calibrating", "local_ms": None, "cloud_ms": None}
 
    local_ms = average(t["processing_ms"] for t in local)  # how long detection takes on this laptop
    speed = upload_speed(local + cloud)  # every upload, from either path, tells us about the network
    if speed:  # if we know the upload speed
        upload_ms = file_size / speed
    else:
        upload_ms = average(t["upload_ms"] for t in cloud) or 0  # use the average cloud upload time
    wait_ms = average(t.get("wait_ms") for t in cloud)  # average measured time from "uploaded" to "result ready"
    if wait_ms is None: 
        wait_ms = (average(t["queue_ms"] for t in cloud) or 0) + average(t["processing_ms"] for t in cloud)  # queue time and cloud YOLO time
    cloud_ms = upload_ms + wait_ms  # the full cloud average
 
    choice = "cloud" if cloud_ms * threshold < local_ms else "local"  # decides
    reason = "estimate"
    if decisions_made % decision_interval == 0:  # every 10th decision...
        choice = "local" if choice == "cloud" else "cloud"  # check the other path, in case it got faster
        reason = "exploring"
 
    return {"choice": choice, "reason": reason, "local_ms": round(local_ms), "cloud_ms": round(cloud_ms)} 