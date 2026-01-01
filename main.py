from flask import Flask, render_template, request, jsonify
import subprocess
import os
import uuid
import zipfile
import shutil
import sys
import re
import signal
import threading
import time
import requests

app = Flask(__name__)
app.config['UPLOAD_FOLDER'] = os.path.abspath('uploads')
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024  # 16MB limit

if not os.path.exists(app.config['UPLOAD_FOLDER']):
    os.makedirs(app.config['UPLOAD_FOLDER'])

# Track running processes
running_processes = {}

# Self-pinging function to keep the server awake
def keep_alive():
    # Wait for the server to start
    time.sleep(10)
    # Replit provides a domain for the web server
    domain = os.environ.get('REPLIT_DEV_DOMAIN')
    if not domain:
        # Fallback to localhost if domain is not set (unlikely in Replit environment)
        domain = "0.0.0.0:5000"
    
    url = f"https://{domain}" if "replit.dev" in domain else f"http://{domain}"
    
    while True:
        try:
            # Ping the server every 30 seconds
            requests.get(url, timeout=5)
            print("Keep-alive ping successful")
        except Exception as e:
            print(f"Keep-alive ping failed: {e}")
        time.sleep(30)

@app.after_request
def add_header(response):
    response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    response.headers['Pragma'] = 'no-cache'
    response.headers['Expires'] = '0'
    return response

@app.route('/')
def index():
    return render_template('index.html')

@app.route('/upload', methods=['POST'])
def upload_file():
    if 'file' not in request.files:
        return jsonify({'error': 'No file part'}), 400
    file = request.files['file']
    if file.filename == '':
        return jsonify({'error': 'No selected file'}), 400
    
    filename = str(uuid.uuid4()) + "_" + file.filename
    filepath = os.path.join(app.config['UPLOAD_FOLDER'], filename)
    file.save(filepath)
    
    is_zip = filename.endswith('.zip')
    return jsonify({
        'filename': filename,
        'filepath': filepath,
        'is_zip': is_zip,
        'message': 'File uploaded successfully'
    })

@app.route('/extract', methods=['POST'])
def extract_file():
    data = request.json
    filename = data.get('filename')
    filepath = os.path.join(app.config['UPLOAD_FOLDER'], filename)
    
    if not os.path.exists(filepath) or not filename.endswith('.zip'):
        return jsonify({'error': 'Invalid file'}), 400
    
    extract_dir = os.path.join(app.config['UPLOAD_FOLDER'], filename + "_extracted")
    if os.path.exists(extract_dir):
        shutil.rmtree(extract_dir)
    os.makedirs(extract_dir)
    
    try:
        with zipfile.ZipFile(filepath, 'r') as zip_ref:
            zip_ref.extractall(extract_dir)
        
        files_list = []
        for root, dirs, files in os.walk(extract_dir):
            for f in files:
                abs_path = os.path.abspath(os.path.join(root, f))
                rel_path = os.path.relpath(abs_path, extract_dir)
                files_list.append({
                    'name': rel_path,
                    'full_path': abs_path
                })
        
        return jsonify({'files': files_list, 'extract_dir': extract_dir})
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/delete', methods=['POST'])
def delete_file():
    data = request.json
    filepath = data.get('filepath')
    filename = data.get('filename') # For zip deletion
    
    try:
        # 1. Handle deletion by filepath (standard file deletion)
        if filepath and os.path.exists(filepath):
            if os.path.isdir(filepath):
                shutil.rmtree(filepath)
            else:
                os.remove(filepath)
                # If we deleted a zip, clean up its extracted folder too
                if filepath.endswith('.zip'):
                    extract_dir = filepath + "_extracted"
                    if os.path.exists(extract_dir):
                        shutil.rmtree(extract_dir)
        
        # 2. Handle deletion by filename (for the main zip reference)
        # This is CRITICAL: it ensures the base .zip file is gone from uploads/
        if filename:
            main_path = os.path.join(app.config['UPLOAD_FOLDER'], filename)
            if os.path.exists(main_path):
                if os.path.isdir(main_path): 
                    shutil.rmtree(main_path)
                else: 
                    os.remove(main_path)
            
            # Also clean up any possible extracted folder associated with this filename
            extract_dir = main_path + "_extracted"
            if os.path.exists(extract_dir):
                shutil.rmtree(extract_dir)

        return jsonify({'message': 'Deleted permanently from system'})
    except Exception as e:
        return jsonify({'error': str(e)}), 500

def auto_fix_code(filepath, error_msg):
    try:
        with open(filepath, 'r') as f:
            content = f.read()
        fixed = False
        for lib in ['os', 'sys', 'json', 'time', 'requests', 'math', 'random']:
            if f"name '{lib}' is not defined" in error_msg and f"import {lib}" not in content:
                content = f"import {lib}\n" + content
                fixed = True
        if fixed:
            with open(filepath, 'w') as f:
                f.write(content)
            return True
    except:
        pass
    return False

def install_missing_package(error_msg):
    match = re.search(r"ModuleNotFoundError: No module named '([^']+)'", error_msg)
    if match:
        package_name = match.group(1)
        try:
            subprocess.run([sys.executable, "-m", "pip", "install", package_name], capture_output=True, text=True, timeout=60)
            return f"Installed missing package: {package_name}"
        except:
            return None
    return None

@app.route('/run', methods=['POST'])
def run_file():
    data = request.json
    filepath = data.get('filepath')
    process_id = data.get('process_id', str(uuid.uuid4()))
    if not filepath or not os.path.exists(filepath):
        return jsonify({'error': f'File not found: {filepath}'}), 404

    logs = []
    try:
        cwd = os.path.dirname(filepath)
        env = os.environ.copy()
        env['PYTHONPATH'] = cwd
        for i in range(3):
            proc = subprocess.Popen(
                [sys.executable, filepath], 
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True, 
                cwd=cwd,
                env=env,
                preexec_fn=os.setsid
            )
            running_processes[process_id] = proc
            try:
                stdout, stderr = proc.communicate(timeout=30)
                del running_processes[process_id]
            except subprocess.TimeoutExpired:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                del running_processes[process_id]
                return jsonify({'output': 'Error: Execution timed out (30s limit)', 'process_id': process_id})
            if proc.returncode == 0:
                break
            pkg_log = install_missing_package(stderr)
            if pkg_log:
                logs.append(pkg_log)
                continue
            if auto_fix_code(filepath, stderr):
                logs.append("Applied auto-fix for missing import in code.")
                continue
            break
        output = ""
        if logs:
            output += "--- SYSTEM LOGS ---\n" + "\n".join(logs) + "\n\n"
        output += "--- EXECUTION OUTPUT ---\n" + (stdout or "No standard output.")
        if stderr:
            output += "\n\n--- ERRORS ---\n" + stderr
        return jsonify({'output': output, 'process_id': process_id})
    except Exception as e:
        return jsonify({'output': f'Unexpected Error: {str(e)}'})

@app.route('/stop', methods=['POST'])
def stop_process():
    data = request.json
    process_id = data.get('process_id')
    if process_id in running_processes:
        proc = running_processes[process_id]
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            del running_processes[process_id]
            return jsonify({'message': 'Stopped successfully'})
        except:
            return jsonify({'error': 'Failed to stop'}), 500
    return jsonify({'error': 'Process not running'}), 404

if __name__ == '__main__':
    # Start the keep-alive thread
    threading.Thread(target=keep_alive, daemon=True).start()
    app.run(host='0.0.0.0', port=5000)
