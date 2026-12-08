import os
import subprocess
import threading
import pexpect
import shutil
import uuid
import zipfile
import tarfile
from flask import Flask, request, jsonify, send_from_directory
from flask_cors import CORS

app = Flask(__name__, static_folder="static", static_url_path="/static")
CORS(app)

HOST = "0.0.0.0"
PORT = 8080

sessions = {}
sessions_lock = threading.Lock()
MAX_BUFFER = 2000

FILE_ROOTS = ["/"]
HIDDEN_PREFIX = "."


def get_shell_path():
    termux_bash = "/data/data/com.termux/files/usr/bin/bash"
    if os.path.exists(termux_bash):
        return termux_bash
    if shutil.which("bash"):
        return shutil.which("bash")
    elif os.path.exists("/bin/bash"):
        return "/bin/bash"
    elif os.path.exists("/bin/sh"):
        return "/bin/sh"
    return "sh"


def _reader(session_id):
    while True:
        with sessions_lock:
            if session_id not in sessions:
                return
            shell = sessions[session_id]["shell"]

        if not shell.isalive():
            return

        try:
            chunk = shell.read_nonblocking(size=4096, timeout=1)
            if chunk:
                with sessions_lock:
                    if session_id in sessions:
                        sessions[session_id]["buffer"].append(chunk)
                        if len(sessions[session_id]["buffer"]) > MAX_BUFFER:
                            del sessions[session_id]["buffer"][: len(sessions[session_id]["buffer"]) - MAX_BUFFER]
        except pexpect.TIMEOUT:
            continue
        except pexpect.EOF:
            return
        except Exception:
            continue


def create_session(name):
    session_id = str(uuid.uuid4())
    shell_cmd = get_shell_path()

    try:
        shell = pexpect.spawn(
            shell_cmd,
            encoding="utf-8",
            timeout=None,
            dimensions=(40, 120),
            echo=False,
        )
        shell.sendline("export PS1=''; export PS2=''; export TERM=xterm-256color; clear")
        shell.sendline("stty -echo 2>/dev/null; stty cols 120 rows 40 2>/dev/null")

        with sessions_lock:
            sessions[session_id] = {
                "shell": shell,
                "name": name or f"Terminal {len(sessions) + 1}",
                "buffer": [],
            }

        threading.Thread(target=_reader, args=(session_id,), daemon=True).start()
        return session_id
    except Exception as e:
        print(f"[!] Error creating session: {e}")
        return None


def _safe_path(path):
    real = os.path.realpath(path)
    for root in FILE_ROOTS:
        if real == os.path.realpath(root) or real.startswith(os.path.realpath(root).rstrip("/") + "/"):
            return real
    return None


# ---------------- Terminal Routes ----------------

@app.route("/")
def index():
    return send_from_directory(".", "index.html")


@app.route("/api/sessions", methods=["GET"])
def get_sessions():
    with sessions_lock:
        active = [{"id": sid, "name": data["name"]} for sid, data in sessions.items() if data["shell"].isalive()]
    return jsonify({"sessions": active})


@app.route("/api/session/create", methods=["POST"])
def api_create_session():
    data = request.get_json() or {}
    name = data.get("name", "").strip()
    sid = create_session(name)
    if sid:
        return jsonify({"ok": True, "id": sid, "name": sessions[sid]["name"]})
    return jsonify({"ok": False, "error": "Failed to start shell"}), 500


@app.route("/api/session/close", methods=["POST"])
def close_session():
    data = request.get_json() or {}
    sid = data.get("id")
    if not sid:
        return jsonify({"ok": False, "error": "Missing session id"}), 400

    with sessions_lock:
        if sid in sessions:
            try:
                sessions[sid]["shell"].close()
            except Exception:
                pass
            del sessions[sid]
            return jsonify({"ok": True})
    return jsonify({"ok": False, "error": "Session not found"}), 404


@app.route("/api/run", methods=["POST"])
def run_command():
    data = request.get_json(force=True)
    sid = data.get("session_id")
    cmd = data.get("cmd", "")

    if not sid or not cmd:
        return jsonify({"ok": False, "error": "Missing session_id or cmd"}), 400

    with sessions_lock:
        if sid not in sessions:
            return jsonify({"ok": False, "error": "Session expired"}), 404
        shell = sessions[sid]["shell"]

    try:
        shell.sendline(cmd)
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/output", methods=["GET"])
def get_output():
    sid = request.args.get("session_id")
    if not sid:
        return jsonify({"ok": False, "error": "Missing session_id"}), 400

    with sessions_lock:
        if sid not in sessions:
            return jsonify({"ok": False, "error": "Session expired"}), 404
        text = "".join(sessions[sid]["buffer"])
        sessions[sid]["buffer"] = []

    return jsonify({"output": text})


@app.route("/api/import", methods=["POST"])
def import_modules():
    try:
        pip_cmd = shutil.which("pip") or shutil.which("pip3") or "pip"
        proc = subprocess.run(
            [pip_cmd, "install", "-r", "requirements.txt"],
            capture_output=True,
            text=True,
            timeout=600,
        )
        out = (proc.stdout or "") + (proc.stderr or "")
        return jsonify({"ok": proc.returncode == 0, "output": out})
    except Exception as e:
        return jsonify({"ok": False, "output": str(e)}), 500


# ---------------- File Manager API ----------------

@app.route("/api/fs/list", methods=["GET"])
def fs_list():
    path = request.args.get("path", "/")
    safe = _safe_path(path)
    if not safe or not os.path.isdir(safe):
        return jsonify({"ok": False, "error": "Invalid or inaccessible path"}), 400

    items = []
    try:
        for entry in os.scandir(safe):
            try:
                st = entry.stat()
                items.append({
                    "name": entry.name,
                    "path": os.path.join(safe, entry.name),
                    "is_dir": entry.is_dir(),
                    "size": st.st_size if entry.is_file() else 0,
                    "modified": st.st_mtime,
                    "hidden": entry.name.startswith(HIDDEN_PREFIX),
                })
            except Exception:
                continue
        items.sort(key=lambda x: (not x["is_dir"], x["name"].lower()))
        return jsonify({
            "ok": True,
            "path": safe,
            "parent": os.path.dirname(safe) if safe != "/" else "/",
            "items": items,
        })
    except PermissionError:
        return jsonify({"ok": False, "error": "Permission denied"}), 403
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/fs/read", methods=["GET"])
def fs_read():
    path = request.args.get("path", "")
    safe = _safe_path(path)
    if not safe or not os.path.isfile(safe):
        return jsonify({"ok": False, "error": "Invalid file"}), 400
    try:
        if os.path.getsize(safe) > 2 * 1024 * 1024:
            return jsonify({"ok": False, "error": "File too large (>2MB)"}), 400
        with open(safe, "r", errors="replace") as f:
            content = f.read()
        return jsonify({"ok": True, "content": content})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/fs/write", methods=["POST"])
def fs_write():
    data = request.get_json() or {}
    path = data.get("path", "")
    content = data.get("content", "")
    safe = _safe_path(path)
    if not safe:
        return jsonify({"ok": False, "error": "Invalid path"}), 400
    try:
        with open(safe, "w") as f:
            f.write(content)
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/fs/mkdir", methods=["POST"])
def fs_mkdir():
    data = request.get_json() or {}
    path = data.get("path", "")
    safe = _safe_path(path)
    if not safe:
        return jsonify({"ok": False, "error": "Invalid path"}), 400
    try:
        os.makedirs(safe, exist_ok=False)
        return jsonify({"ok": True})
    except FileExistsError:
        return jsonify({"ok": False, "error": "Already exists"}), 400
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/fs/delete", methods=["POST"])
def fs_delete():
    data = request.get_json() or {}
    path = data.get("path", "")
    safe = _safe_path(path)
    if not safe or safe == "/":
        return jsonify({"ok": False, "error": "Invalid path"}), 400
    try:
        if os.path.isdir(safe) and not os.path.islink(safe):
            shutil.rmtree(safe)
        else:
            os.remove(safe)
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/fs/copy", methods=["POST"])
def fs_copy():
    data = request.get_json() or {}
    srcs = data.get("sources", [])
    dest_dir = data.get("dest", "")
    if not srcs or not dest_dir:
        return jsonify({"ok": False, "error": "Missing sources or dest"}), 400
    dest_safe = _safe_path(dest_dir)
    if not dest_safe or not os.path.isdir(dest_safe):
        return jsonify({"ok": False, "error": "Invalid destination"}), 400
    try:
        results = []
        for src in srcs:
            s = _safe_path(src)
            if not s:
                results.append({"src": src, "ok": False, "error": "invalid"})
                continue
            target = os.path.join(dest_safe, os.path.basename(s))
            if os.path.isdir(s):
                shutil.copytree(s, target, dirs_exist_ok=True)
            else:
                shutil.copy2(s, target)
            results.append({"src": src, "ok": True})
        return jsonify({"ok": True, "results": results})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/fs/move", methods=["POST"])
def fs_move():
    data = request.get_json() or {}
    src = data.get("src", "")
    dest = data.get("dest", "")
    s = _safe_path(src)
    d = _safe_path(dest)
    if not s or not d:
        return jsonify({"ok": False, "error": "Invalid path"}), 400
    try:
        if os.path.isdir(d):
            d = os.path.join(d, os.path.basename(s))
        shutil.move(s, d)
        return jsonify({"ok": True, "dest": d})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/fs/upload", methods=["POST"])
def fs_upload():
    dest_dir = request.form.get("path", "")
    dest_safe = _safe_path(dest_dir)
    if not dest_safe or not os.path.isdir(dest_safe):
        return jsonify({"ok": False, "error": "Invalid destination"}), 400
    files = request.files.getlist("files")
    if not files:
        return jsonify({"ok": False, "error": "No files"}), 400
    saved = []
    try:
        for f in files:
            if not f.filename:
                continue
            fname = os.path.basename(f.filename)
            target = os.path.join(dest_safe, fname)
            f.save(target)
            saved.append(fname)
        return jsonify({"ok": True, "saved": saved})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/fs/download", methods=["GET"])
def fs_download():
    path = request.args.get("path", "")
    safe = _safe_path(path)
    if not safe or not os.path.isfile(safe):
        return jsonify({"ok": False, "error": "Invalid file"}), 400
    return send_from_directory(os.path.dirname(safe), os.path.basename(safe), as_attachment=True)


@app.route("/api/fs/rename", methods=["POST"])
def fs_rename():
    data = request.get_json() or {}
    path = data.get("path", "")
    new_name = data.get("new_name", "").strip()
    if not new_name or "/" in new_name or "\\" in new_name:
        return jsonify({"ok": False, "error": "Invalid name"}), 400
    safe = _safe_path(path)
    if not safe:
        return jsonify({"ok": False, "error": "Invalid path"}), 400
    new_path = os.path.join(os.path.dirname(safe), new_name)
    if _safe_path(new_path) is None:
        return jsonify({"ok": False, "error": "Invalid destination"}), 400
    try:
        os.rename(safe, new_path)
        return jsonify({"ok": True, "path": new_path})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/fs/extract", methods=["POST"])
def fs_extract():
    data = request.get_json() or {}
    path = data.get("path", "")
    dest_dir = data.get("dest", "")
    safe = _safe_path(path)
    dest_safe = _safe_path(dest_dir) if dest_dir else (os.path.dirname(safe) if safe else None)
    if not safe or not os.path.isfile(safe):
        return jsonify({"ok": False, "error": "Invalid archive file"}), 400
    if not dest_safe or not os.path.isdir(dest_safe):
        return jsonify({"ok": False, "error": "Invalid destination"}), 400

    try:
        lower = safe.lower()
        if lower.endswith(".zip"):
            with zipfile.ZipFile(safe, "r") as zf:
                for member in zf.namelist():
                    target = os.path.realpath(os.path.join(dest_safe, member))
                    if not (target == os.path.realpath(dest_safe)
                            or target.startswith(os.path.realpath(dest_safe).rstrip("/") + "/")):
                        return jsonify({"ok": False, "error": f"Unsafe path in zip: {member}"}), 400
                zf.extractall(dest_safe)
        elif lower.endswith((".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz")):
            with tarfile.open(safe, "r:*") as tf:
                for member in tf.getmembers():
                    target = os.path.realpath(os.path.join(dest_safe, member.name))
                    if not (target == os.path.realpath(dest_safe)
                            or target.startswith(os.path.realpath(dest_safe).rstrip("/") + "/")):
                        return jsonify({"ok": False, "error": f"Unsafe path in tar: {member.name}"}), 400
                tf.extractall(dest_safe)
        else:
            return jsonify({"ok": False, "error": "Unsupported archive. Use .zip / .tar / .tar.gz"}), 400
        return jsonify({"ok": True, "dest": dest_safe})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/fs/compress", methods=["POST"])
def fs_compress():
    data = request.get_json() or {}
    sources = data.get("sources", [])
    dest_dir = data.get("dest", "")
    archive_name = data.get("name", "archive.zip")
    if not sources:
        return jsonify({"ok": False, "error": "No sources"}), 400
    dest_safe = _safe_path(dest_dir)
    if not dest_safe or not os.path.isdir(dest_safe):
        return jsonify({"ok": False, "error": "Invalid destination"}), 400
    if not archive_name.endswith(".zip"):
        archive_name += ".zip"
    archive_path = _safe_path(os.path.join(dest_safe, archive_name))
    if not archive_path:
        return jsonify({"ok": False, "error": "Invalid archive path"}), 400

    try:
        with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for src in sources:
                s = _safe_path(src)
                if not s or not os.path.exists(s):
                    continue
                if os.path.isdir(s):
                    base_parent = os.path.dirname(s)
                    for root, dirs, files in os.walk(s):
                        for f in files:
                            full = os.path.join(root, f)
                            arc = os.path.relpath(full, base_parent)
                            zf.write(full, arc)
                else:
                    zf.write(s, os.path.basename(s))
        return jsonify({"ok": True, "path": archive_path})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/host", methods=["POST"])
def start_host():
    return jsonify({"ok": True, "msg": "Host ready. Create a session to start."})


if __name__ == "__main__":
    print(f"[+] Marco Console running at http://{HOST}:{PORT}")
    app.run(host=HOST, port=PORT, threaded=True, debug=False)