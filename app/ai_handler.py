#!/usr/bin/env python3
"""
AI Middleware Server - Dedicated Amharic Production SIP Service
Optimized exclusively for low-latency Amharic (am-ET) voice processing.
Tailored for a 2 vCPU / 8 GB RAM Hostinger VPS instance capacity footprint.
Imports strict language engine parameters from modular profile layout files.
"""
import os
import sys
import time
import queue
import logging
import threading
import tempfile
import psycopg2
import numpy as np

from google import genai
from google.genai import types
from faster_whisper import WhisperModel
import azure.cognitiveservices.speech as speechsdk
import pjsua2 as pj

from profile_config import AMHARIC_PROFILE

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    handlers=[logging.StreamHandler(sys.stdout)]
)
logger = logging.getLogger("AmharicAiEngine")

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
AZURE_SPEECH_KEY = os.getenv("AZURE_SPEECH_KEY")
AZURE_SPEECH_REGION = os.getenv("AZURE_SPEECH_REGION")
MODE = os.getenv("DEPLOYMENT_MODE", "KAMAILIO_LOOPBACK")
YEASTAR_PBX_IP = os.getenv("YEASTAR_PBX_IP")
YEASTAR_EXT_NUM = os.getenv("YEASTAR_EXT_NUM", "700")
YEASTAR_PASSWORD = os.getenv("YEASTAR_PASSWORD")

DB_HOST = os.getenv("DB_HOST", "127.0.0.1")
DB_NAME = os.getenv("DB_NAME", "ai_telephony")
DB_USER = os.getenv("DB_USER", "postgres")
DB_PASSWORD = os.getenv("DB_PASSWORD")

def init_production_database():
    try:
        conn = psycopg2.connect(host=DB_HOST, database=DB_NAME, user=DB_USER, password=DB_PASSWORD)
        cursor = conn.cursor()
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS call_detail_records (
                id SERIAL PRIMARY KEY,
                call_session_id VARCHAR(50) UNIQUE NOT NULL,
                caller_identity VARCHAR(50),
                selected_language VARCHAR(40) DEFAULT 'Amharic Dedicated',
                start_timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                end_timestamp TIMESTAMP,
                total_duration_seconds INT DEFAULT 0
            );
        """)
        conn.commit()
        cursor.close()
        conn.close()
        logger.info("Database connection schema successfully validated.")
    except Exception as err:
        logger.error("Database connection initialization failed: %s", err)

logger.info("Loading local Faster-Whisper 'small' model mapped to 2 CPU processing cores...")
whisper_model = WhisperModel(
    "small",
    device="cpu",
    compute_type="int8",
    cpu_threads=2,
    num_workers=1
)
logger.info("Model loading complete. Transcription pipeline ready.")

class CallSessionContainer:
    def __init__(self, call_id: str):
        self.call_id = call_id
        self.is_running = True
        self.lock = threading.Lock()

class EnterpriseAiCall(pj.Call):
    def __init__(self, acc: pj.Account, call_id: int = pj.PJSUA_INVALID_ID):
        super().__init__(acc, call_id)
        self.container = None
        self.unique_id = f"call_{int(time.time())}"

    def onCallState(self, prm: pj.OnCallStateParam):
        info = self.getInfo()
        if info.state == pj.PJSIP_INV_STATE_CONFIRMED:
            self.container = CallSessionContainer(self.unique_id)
            self._db_log_call_start(info.remoteUri)
            threading.Thread(target=self._execute_amharic_pipeline, args=(self.container,), daemon=True).start()
        elif info.state == pj.PJSIP_INV_STATE_DISCONNECTED:
            if self.container:
                with self.container.lock:
                    self.container.is_running = False
                self._db_log_call_end()

    def onCallMediaState(self, prm: pj.OnCallMediaStateParam):
        info = self.getInfo()
        for i in range(len(info.media)):
            if info.media[i].type == pj.PJMEDIA_TYPE_AUDIO and self.getMedia(i):
                audio_media = pj.AudioMedia.typecastFromMedia(self.getMedia(i))
                if self.container:
                    logger.info("Audio media established for call %s", self.unique_id)

    def _execute_amharic_pipeline(self, container: CallSessionContainer):
        gemini_client = genai.Client(api_key=GEMINI_API_KEY)
        azure_config = speechsdk.SpeechConfig(subscription=AZURE_SPEECH_KEY, region=AZURE_SPEECH_REGION)
        azure_config.speech_synthesis_voice_name = AMHARIC_PROFILE["azure_voice"]
        azure_config.set_speech_synthesis_output_format(speechsdk.SpeechSynthesisOutputFormat.Raw8Khz16BitMonoPcm)
        session_synthesizer = speechsdk.SpeechSynthesizer(speech_config=azure_config, audio_config=None)
        gemini_config = types.GenerateContentConfig(
            system_instruction=AMHARIC_PROFILE["instruction"],
            temperature=0.3
        )
        greeting = AMHARIC_PROFILE["greeting"]
        logger.info("Channel connection established. Streaming welcome greeting to user RTP target.")
        result = session_synthesizer.speak_text_async(greeting).get()
        if result.reason == speechsdk.ResultReason.SynthesizingAudioCompleted:
            raw_pcm = result.audio_data
            tmp = tempfile.NamedTemporaryFile(suffix=".raw", delete=False)
            tmp.write(raw_pcm)
            tmp.close()
            try:
                player = pj.AudioMediaPlayer()
                player.create(tmp.name, pj.PJMEDIA_FILE_NO_LOOP)
                info = self.getInfo()
                for i in range(len(info.media)):
                    if info.media[i].type == pj.PJMEDIA_TYPE_AUDIO and self.getMedia(i):
                        audio_media = pj.AudioMedia.typecastFromMedia(self.getMedia(i))
                        audio_media.startTransmit(player)
                        time.sleep(len(raw_pcm) / (16000 * 2))
                        audio_media.stopTransmit(player)
                        break
                player.delete()
            except Exception as e:
                logger.error("Greeting playback failed: %s", e)
            finally:
                os.unlink(tmp.name)
        logger.info("Pipeline placeholder: real-time audio processing requires pjsua2 AudioMediaPort or alternative media framework.")

    def _db_log_call_start(self, remote_uri: str):
        try:
            conn = psycopg2.connect(host=DB_HOST, database=DB_NAME, user=DB_USER, password=DB_PASSWORD)
            cursor = conn.cursor()
            cursor.execute(
                "INSERT INTO call_detail_records (call_session_id, caller_identity) VALUES (%s, %s);",
                (self.unique_id, remote_uri)
            )
            conn.commit()
            cursor.close()
            conn.close()
        except Exception as e:
            logger.error("Failed to insert log metric to PostgreSQL container: %s", e)

    def _db_log_call_end(self):
        try:
            conn = psycopg2.connect(host=DB_HOST, database=DB_NAME, user=DB_USER, password=DB_PASSWORD)
            cursor = conn.cursor()
            cursor.execute("""UPDATE call_detail_records SET end_timestamp = CURRENT_TIMESTAMP, total_duration_seconds = EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - start_timestamp)) WHERE call_session_id = %s;""", (self.unique_id,))
            conn.commit()
            cursor.close()
            conn.close()
        except Exception as e:
            logger.error("Failed to update execution trace to PostgreSQL container: %s", e)

class EnterpriseSIPApplication:
    def init(self):
        self.endpoint = pj.Endpoint()
        self.endpoint.libCreate()
        self.ep_config = pj.EpConfig()
        self.ep_config.uaConfig.userAgent = "AI-Docker-Core-Amharic"
        self.ep_config.logConfig.level = 0
        self.endpoint.libInit(self.ep_config)
        self.account_config = pj.AccountConfig()
        self.account = pj.Account()

        if MODE == "YEASTAR_PRODUCTION":
            self.transport_config = pj.TransportConfig()
            self.transport_config.port = 5060
            self.endpoint.transportCreate(pj.PJSIP_TRANSPORT_UDP, self.transport_config)
            self.endpoint.libStart()
            self.account_config.idUri = f"sip:{YEASTAR_EXT_NUM}@{YEASTAR_PBX_IP}"
            self.account_config.regConfig.registrarUri = f"sip:{YEASTAR_PBX_IP}"
            self.account_config.sipConfig.authCreds.append(pj.AuthCredInfo("digest", "*", YEASTAR_EXT_NUM, 0, YEASTAR_PASSWORD))
            self.account.create(self.account_config)
            logger.info(f"Outward client mode armed. Registering to Yeastar PBX at {YEASTAR_PBX_IP} as extension {YEASTAR_EXT_NUM}.")
        else:
            self.transport_config = pj.TransportConfig()
            self.transport_config.port = 5070
            self.transport_config.boundAddress = "0.0.0.0"
            self.endpoint.transportCreate(pj.PJSIP_TRANSPORT_UDP, self.transport_config)
            self.endpoint.libStart()
            self.account_config.idUri = f"sip:127.0.0.1:5070"
            self.account.create(self.account_config)
            logger.info("Standalone laboratory mode armed. Listening on loopback adapter port 5070.")

        self.account.onIncomingCall = lambda prm: self.endpoint.libRegisterThread("AiCallTh") or EnterpriseAiCall(self.account, prm.callId).answer(pj.CallOpParam(statusCode=200))

    def serve_forever(self):
        logger.info("Amharic Telephony Core fully online. Awaiting inbound audio frame links...")
        try:
            while True:
                time.sleep(1)
        finally:
            self.endpoint.libDestroy()

if __name__ == "__main__":
    init_production_database()
    app = EnterpriseSIPApplication()
    app.serve_forever()
