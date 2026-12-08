import os
import re
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import quote
from fastapi import FastAPI, UploadFile, File, HTTPException, Form, BackgroundTasks
from fastapi.responses import FileResponse
import librosa
import numpy as np
import imageio_ffmpeg
import yt_dlp
import uuid

app = FastAPI()
FFMPEG_EXE = imageio_ffmpeg.get_ffmpeg_exe()
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

NOTE_NAMES = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B']
youtube_jobs = {}
separation_jobs = {}


@app.get("/")
async def index():
    return FileResponse(os.path.join(BASE_DIR, "index.html"))


@app.get("/style.css")
async def stylesheet():
    return FileResponse(os.path.join(BASE_DIR, "style.css"), media_type="text/css")


def estimate_key(y, sr):
    chroma = librosa.feature.chroma_stft(y=y, sr=sr)
    chroma_vals = np.sum(chroma, axis=1)
    key_idx = np.argmax(chroma_vals)
    key_name = NOTE_NAMES[key_idx]
    
    major_profile = [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88]
    minor_profile = [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 2.69, 3.34, 3.17, 3.42]
    
    chroma_shifted = np.roll(chroma_vals, -key_idx)
    maj_corr = np.corrcoef(chroma_shifted, major_profile)[0, 1]
    min_corr = np.corrcoef(chroma_shifted, minor_profile)[0, 1]
    
    mode = "Major" if maj_corr > min_corr else "Minor"
    return f"{key_name} {mode}"

@app.post("/api/separate")
async def separate_audio(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    output_format: str = Form("wav"),
    model: str = Form("htdemucs"),
):
    if output_format not in {"wav", "mp3"}:
        raise HTTPException(status_code=400, detail="Output format must be wav or mp3")
    if model not in {"htdemucs", "htdemucs_ft", "bs_roformer"}:
        raise HTTPException(status_code=400, detail="Unsupported separation model")

    original_filename = os.path.basename((file.filename or "audio").replace("\\", "/"))
    extension = os.path.splitext(original_filename)[1]
    if not re.fullmatch(r"\.[A-Za-z0-9]{1,10}", extension):
        extension = ".audio"
    filename = f"audio{extension.lower()}"
    temp_dir = tempfile.mkdtemp()
    input_path = os.path.join(temp_dir, filename)

    try:
        with open(input_path, "wb") as buffer:
            shutil.copyfileobj(file.file, buffer)
    except Exception as e:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise HTTPException(status_code=500, detail=str(e))

    task_id = uuid.uuid4().hex
    separation_jobs[task_id] = {
        "status": "queued",
        "progress": 0,
        "stage": "Preparing separation",
        "eta": None,
    }
    background_tasks.add_task(run_separation, task_id, input_path, filename, temp_dir, output_format, model)
    return {"task_id": task_id}


def run_separation(task_id, input_path, filename, temp_dir, output_format, model):
    job = separation_jobs[task_id]
    try:
        if model == "bs_roformer":
            job.update({"status": "separating", "stage": "Loading BS-RoFormer model"})
            output_folder = os.path.join(temp_dir, "bs_roformer")
            separator_script = (
                "import sys\n"
                "import beartype\n"
                "_original_beartype = beartype.beartype\n"
                "def _compatible_beartype(obj=None, *args, **kwargs):\n"
                "    if obj is None:\n"
                "        return lambda target: _compatible_beartype(target, *args, **kwargs)\n"
                "    if getattr(obj, '__qualname__', '') == 'BSRoformer.__init__':\n"
                "        return obj\n"
                "    return _original_beartype(obj, *args, **kwargs)\n"
                "beartype.beartype = _compatible_beartype\n"
                "from audio_separator.separator import Separator\n"
                "separator = Separator(output_dir=sys.argv[2], output_format='WAV')\n"
                "separator.load_model(model_filename='model_bs_roformer_ep_317_sdr_12.9755.ckpt')\n"
                "print('APP_SEPARATION_STARTED', flush=True)\n"
                "outputs = separator.separate(sys.argv[1], {'Vocals': 'vocals', 'Instrumental': 'no_vocals'})\n"
                "print('APP_SEPARATION_OUTPUTS=' + '|'.join(outputs), flush=True)\n"
            )
            command = [sys.executable, "-c", separator_script, input_path, output_folder]
        else:
            job.update({"status": "separating", "stage": "Loading model and separating stems"})
            command = [
                sys.executable, "-u", "-m", "demucs", "-n", model, "--two-stems", "vocals", input_path, "-o", temp_dir
            ]
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
        )
        output_queue = queue.Queue()

        def read_process_output():
            try:
                while chunk := process.stdout.read(4096):
                    output_queue.put(chunk)
            finally:
                output_queue.put(None)

        output_reader = threading.Thread(target=read_process_output, daemon=True)
        output_reader.start()
        output_buffer = b""
        separation_started_at = None
        total_passes = 4 if model == "htdemucs_ft" else 1
        completed_passes = 0
        last_pass_progress = 0
        outputs_buffer = b""

        while True:
            try:
                chunk = output_queue.get(timeout=0.25)
            except queue.Empty:
                continue
            if chunk is None:
                break

            output_buffer = (output_buffer + chunk)[-8192:]
            outputs_buffer = (outputs_buffer + chunk)[-16384:]
            if separation_started_at is None and b"Separating track" in output_buffer:
                separation_started_at = time.monotonic()
                job.update({"stage": "Separating stems"})
            if model == "bs_roformer" and separation_started_at is None and b"APP_SEPARATION_STARTED" in output_buffer:
                separation_started_at = time.monotonic()
                job.update({"stage": "Separating stems with BS-RoFormer"})
            percentages = re.findall(rb"\b(\d{1,3})%", output_buffer) if separation_started_at else []
            if percentages:
                for percentage in percentages:
                    pass_progress = min(100, int(percentage))
                    if last_pass_progress >= 90 and pass_progress <= 10 and completed_passes < total_passes - 1:
                        completed_passes += 1
                    if pass_progress < last_pass_progress and pass_progress > 10:
                        continue

                    last_pass_progress = pass_progress
                    overall_fraction = (completed_passes + pass_progress / 100) / total_passes
                    overall_progress = min(99, round(overall_fraction * 100))
                    eta = None
                    if separation_started_at is not None and overall_fraction > 0:
                        elapsed = time.monotonic() - separation_started_at
                        eta = max(1, round(elapsed * (1 - overall_fraction) / overall_fraction))
                    job.update({
                        "progress": max(job["progress"], overall_progress),
                        "stage": (
                            f"Separating stems (pass {completed_passes + 1}/{total_passes})"
                            if total_passes > 1 else
                            "Separating stems with BS-RoFormer" if model == "bs_roformer" else "Separating stems"
                        ),
                        "eta": eta,
                    })
                output_buffer = output_buffer[-64:]

        return_code = process.wait()
        output_reader.join()
        if return_code:
            error_output = outputs_buffer.decode("utf-8", errors="replace").strip()
            raise RuntimeError(error_output[-2000:] or f"Demucs exited with code {return_code}")

        base_name = os.path.splitext(filename)[0]
        if model == "bs_roformer":
            output_lines = outputs_buffer.decode("utf-8", errors="replace").splitlines()
            output_line = next((line for line in reversed(output_lines) if line.startswith("APP_SEPARATION_OUTPUTS=")), None)
            if output_line:
                output_paths = output_line.removeprefix("APP_SEPARATION_OUTPUTS=").split("|")
                resolved_paths = [
                    path if os.path.isabs(path) else os.path.join(output_folder, path)
                    for path in output_paths
                ]
                paths_by_name = {os.path.basename(path): path for path in resolved_paths}
                vocals_path = paths_by_name.get("vocals.wav")
                instrumental_path = paths_by_name.get("no_vocals.wav")
            else:
                vocals_path = os.path.join(output_folder, "vocals.wav")
                instrumental_path = os.path.join(output_folder, "no_vocals.wav")
        else:
            output_folder = os.path.join(temp_dir, model, base_name)
            vocals_path = os.path.join(output_folder, "vocals.wav")
            instrumental_path = os.path.join(output_folder, "no_vocals.wav")

        if not os.path.isfile(vocals_path) or not os.path.isfile(instrumental_path):
            raise FileNotFoundError("The separation model did not create both output stems")

        if output_format == "mp3":
            job.update({"status": "converting", "stage": "Converting stems to MP3", "progress": 95, "eta": None})
            converted_paths = []
            for source_path in (vocals_path, instrumental_path):
                converted_path = os.path.splitext(source_path)[0] + ".mp3"
                subprocess.run([
                    FFMPEG_EXE, "-y", "-i", source_path, "-codec:a", "libmp3lame", "-b:a", "320k", converted_path
                ], check=True, capture_output=True, text=True)
                os.remove(source_path)
                converted_paths.append(converted_path)
            vocals_path, instrumental_path = converted_paths

        job.update({
            "status": "complete",
            "progress": 100,
            "stage": "Separation complete",
            "eta": 0,
            "format": output_format,
            "model": model,
            "vocals_url": f"/api/download?path={quote(vocals_path)}",
            "instrumental_url": f"/api/download?path={quote(instrumental_path)}"
        })
    except Exception as e:
        shutil.rmtree(temp_dir, ignore_errors=True)
        job.update({"status": "error", "stage": "Separation failed", "error": str(e)})


@app.get("/api/separate/progress/{task_id}")
async def separation_progress(task_id: str):
    job = separation_jobs.get(task_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Separation task not found")
    return job

@app.post("/api/analyze")
async def analyze_audio(file: UploadFile = File(...)):
    temp_dir = tempfile.mkdtemp()
    input_path = os.path.join(temp_dir, file.filename)
    
    with open(input_path, "wb") as buffer:
        shutil.copyfileobj(file.file, buffer)
        
    try:
        y, sr = librosa.load(input_path, duration=60)
        tempo, _ = librosa.beat.beat_track(y=y, sr=sr)
        bpm = int(np.round(np.atleast_1d(tempo)[0]))
        key = estimate_key(y, sr)
        
        return {"filename": file.filename, "bpm": bpm, "key": key}
    finally:
        if os.path.exists(temp_dir):
            shutil.rmtree(temp_dir)

@app.post("/api/youtube")
async def download_youtube(background_tasks: BackgroundTasks, url: str = Form(...), format: str = Form(...)):
    if format not in {"mp3", "mp4"}:
        raise HTTPException(status_code=400, detail="Format must be mp3 or mp4")

    task_id = uuid.uuid4().hex
    youtube_jobs[task_id] = {
        "status": "queued",
        "progress": 0,
        "title": "",
        "speed": None,
        "eta": None,
    }
    background_tasks.add_task(run_youtube_download, task_id, url, format)
    return {"task_id": task_id}


def run_youtube_download(task_id, url, format):
    temp_dir = tempfile.mkdtemp()

    def progress_hook(data):
        job = youtube_jobs[task_id]
        job["title"] = data.get("info_dict", {}).get("title", job["title"])
        if data.get("status") == "downloading":
            total = data.get("total_bytes") or data.get("total_bytes_estimate")
            job.update({
                "status": "downloading",
                "progress": round(data.get("downloaded_bytes", 0) * 100 / total, 1) if total else job["progress"],
                "speed": data.get("speed"),
                "eta": data.get("eta"),
            })
        elif data.get("status") == "finished":
            job.update({"status": "converting", "progress": 100, "speed": None, "eta": None})

    def postprocessor_hook(data):
        if data.get("status") in {"started", "processing"}:
            youtube_jobs[task_id]["status"] = "converting"

    ydl_opts = {
        'outtmpl': os.path.join(temp_dir, '%(title)s.%(ext)s'),
        'ffmpeg_location': FFMPEG_EXE,
        'no_color': True,
        'noplaylist': True,
        'progress_hooks': [progress_hook],
        'postprocessor_hooks': [postprocessor_hook],
    }
    
    if format == 'mp3':
        ydl_opts.update({
            'format': 'bestaudio/best',
            'postprocessors': [{
                'key': 'FFmpegExtractAudio',
                'preferredcodec': 'mp3',
                'preferredquality': '192',
            }],
        })
    else:
        ydl_opts.update({
            'format': 'bestvideo+bestaudio/best',
        })
        
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            filename = ydl.prepare_filename(info)
            if format == 'mp3':
                filename = os.path.splitext(filename)[0] + '.mp3'

        youtube_jobs[task_id].update({
            "status": "complete",
            "progress": 100,
            "download_url": f"/api/download?path={quote(filename)}",
        })
    except Exception as e:
        shutil.rmtree(temp_dir, ignore_errors=True)
        youtube_jobs[task_id].update({"status": "error", "error": str(e)})


@app.get("/api/youtube/progress/{task_id}")
async def youtube_download_progress(task_id: str):
    job = youtube_jobs.get(task_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Download task not found")
    return job

@app.get("/api/download")
async def download_file(path: str):
    if os.path.exists(path):
        return FileResponse(path, filename=os.path.basename(path))
    raise HTTPException(status_code=404, detail="File not found")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)