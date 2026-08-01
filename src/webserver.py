import os
from dotenv import load_dotenv
from flask import Flask
from threading import Thread

import logging

logger = logging.getLogger("discord_logger")

load_dotenv()
WEB_HOST = os.environ["WEB_HOST"]
WEB_PORT = os.environ["WEB_PORT"]

app = Flask('')

@app.route('/')
def home():
    return "Discord bot ok"

def run():
    try:
        app.run(host=WEB_HOST, port=WEB_PORT)
    except KeyboardInterrupt as e:
        logger.info("Discord webserver stopped manually (Ctrl+C)")
    except Exception as e:
        logger.critical(f"Unexpected error occurred: {e}", exc_info=True)

def keep_alive():
    t = Thread(target=run)
    t.start()