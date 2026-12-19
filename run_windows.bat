@echo off
REM HelpNear prototype: start on Windows
pip install -r requirements.txt
if not exist data\node_central\central.db python mockdata.py
start http://127.0.0.1:5000
python app.py
