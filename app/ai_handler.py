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
import psycopg2
import numpy as np

from google import genai
from google.genai import types
from faster_whisper import WhisperModel
import azure.cognitiveservices.speech as speechsdk
import pjsua2 as pj

# Dynamic separation import
from profile_config import AMHARIC_PROFILE

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    handlers=[logging.StreamHandler(sys.stdout)]
)
logger = logging.getLogger("AmharicAiEngine")

# Load parameters directly from container runtime configurations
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
    """Validates the persistent Call Detail Record schema inside the database cluster."""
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

# Optimized explicitly for 2 vCPU / 8 GB RAM capacity limits
# Upgraded from 'base' to 'small' for higher Ge'ez script translation accuracy benchmarks
logger.info("Loading local Faster-Whisper 'small' model mapped to 2 CPU processing cores...")
whisper_model = WhisperModel(
    "small", 
    device="cpu", 
    compute_type="int8",
    cpu_threads=2,       # Hard-bound thread allocation prevents kernel scheduling latency spikes
    num_workers=1
)
logger.info("Model loading complete. Transcription pipeline ready.")

class CallSessionContainer:
    def __init__(self, call_id: str):
        self.call_id = call_id
        self.inbound_queue = queue.Queue()
        self.outbound_queue = queue.Queue()
        self.is_running = True
        self.lock = threading.Lock()

class ProductionAudioMediaPort(pj.AudioMediaPort):
    """Binds directly with PJMEDIA to handle raw 8kHz Linear PCM stream hooks."""
    def __init__(self, container: CallSessionContainer):
        super().__init__()
        self.container = container
        self.setting = pj.MediaPortSetting()
        self.setting.samplingRate = 8000
        self.setting.channelCount = 1
        self.setting.bitsPerSample = 16
        self.setting.samplesPerFrame = 160
        self.createPort(f"AiPort_{container.call_id}", self.setting)

    def on_frame_requested(self, frame: pj.MediaFrame):
        if not self.container.outbound_queue.empty():
            frame.buf = self.container.outbound_queue.get_nowait()
        else:
            frame.buf = b'\x00' * 320
        frame.type = pj.PJMEDIA_FRAME_TYPE_AUDIO

    def on_frame_received(self, frame: pj.MediaFrame):
        if frame.type == pj.PJMEDIA_FRAME_TYPE_AUDIO and len(frame.buf) > 0:
            if self.container.is_running:
                self.container.inbound_queue.put(bytes(frame.buf))

class EnterpriseAiCall(pj.Call):
    """Manages the full automated lifecycle of a singular active Amharic phone session."""
    def __init__(self, acc: pj.Account, call_id: int = pj.PJSUA_INVALID_ID):
        super().__init__(acc, call_id)
        self.container = None
        self.media_port = None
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
                    self.media_port = ProductionAudioMediaPort(self.container)
                    self.media_port.startTransmit(audio_media)
                    audio_media.startTransmit(self.media_port)

    def _execute_amharic_pipeline(self, container: CallSessionContainer):
        """Orchestrates native local transcription, Gemini processing, and Azure synthesis."""
        gemini_client = genai.Client(api_key=GEMINI_API_KEY)
        
        # Configure the Azure Speech core to target the Mekdes Neural voice model
        azure_config = speechsdk.SpeechConfig(subscription=AZURE_SPEECH_KEY, region=AZURE_SPEECH_REGION)
        azure_config.speech_synthesis_voice_name = AMHARIC_PROFILE["azure_voice"]
        azure_config.set_speech_synthesis_output_format(speechsdk.SpeechSynthesisOutputFormat.Raw8Khz16BitMonoPcm)
        session_synthesizer = speechsdk.SpeechSynthesizer(speech_config=azure_config, audio_config=None)
        
        # Configure Gemini parameter definitions with the Amharic system instruction skill
        gemini_config = types.GenerateContentConfig(
            system_instruction=AMHARIC_PROFILE["instruction"],
            temperature=0.3
        )
        
        # Instantly play the automated welcome greeting stream over the telephony channel
        logger.info("Channel connection established. Streaming welcome greeting to user RTP target.")
        self._render_and_queue_tts(container, session_synthesizer, AMHARIC_PROFILE["greeting"])
        
        audio_buffer = b""
        while True:
            with container.lock:
                if not container.is_running: 
                    break
            try:
                while not container.inbound_queue.empty():
                    audio_buffer += container.inbound_queue.get_nowait()
            except queue.Empty:
                pass
                
            # Process the input stream array chunks every 2 seconds (32000 raw bytes)
            if len(audio_buffer) >= 32000:
                audio_np = np.frombuffer(audio_buffer, dtype=np.int16).astype(np.float32) / 32768.0
                audio_buffer = b""
                
                # Direct local execution via faster-whisper without third-party cloud components
                segments, _ = whisper_model.transcribe(audio_np, beam_size=1, language=AMHARIC_PROFILE["whisper_code"])
                transcript = " ".join([seg.text for seg in segments]).strip()
                
                if transcript:
                    logger.info("STT Transcription Output: %s", transcript)
                    response = gemini_client.models.generate_content(
                        model="gemini-1.5-flash", 
                        contents=transcript,
                        config=gemini_config
                    )
                    ai_reply = response.text.strip()
                    logger.info("Gemini Language Engine Response: %s", ai_reply)
                    self._render_and_queue_tts(container, session_synthesizer, ai_reply)
            time.sleep(0.1)

    def _render_and_queue_tts(self, container: CallSessionContainer, synthesizer: speechsdk.SpeechSynthesizer, text: str):
        result = synthesizer.speak_text_async(text).get()
        if result.reason == speechsdk.ResultReason.SynthesizingAudioCompleted:
            raw_pcm = result.audio_data
            chunk_size = 320
            for offset in range(0, len(raw_pcm), chunk_size):
                chunk = raw_pcm[offset:offset + chunk_size]
                if len(chunk) < chunk_size:
                    chunk = chunk + b'\x00' * (chunk_size - len(chunk))
                container.outbound_queue.put(chunk)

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
           cursor.execute("""UPDATE call_detail_recordsSET end_timestamp = CURRENT_TIMESTAMP,total_duration_seconds = EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - start_timestamp))WHERE call_session_id = %s;""",(self.unique_id,))
           conn.commit()
           cursor.close()
           conn.close()
        except Exception as e:
               logger.error("Failed to update execution trace to PostgreSQL container: %s", e)


class EnterpriseSIPApplication:

   """Manages outward SIP trunk client registrations or local proxy listener bindings."""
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
            # Direct Outward PBX Extension Client Registration Path (PDF Section 10.3)
           self.transport_config = pj.TransportConfig()
           self.transport_config.port = 5060
           self.endpoint.transportCreate(pj.PJSIP_TRANSPORT_UDP, self.transport_config)
           self.endpoint.libStart()
           self.account_config.idUri = f"sip:{YEASTAR_EXT_NUM}@{YEASTAR_PBX_IP}"
           self.account_config.regConfig.registrarUri = f"sip:{YEASTAR_PBX_IP}"
           self.account_config.sipConfig.authCreds.append(pj.AuthCredInfo("digest", "*", YEASTAR_EXT_NUM, 0, YEASTAR_PASSWORD))
           self.account.create(self.account_config)
           logger.info(f"Outward client mode armed. Registering to Yeastar PBX at {YEASTAR_PBX_IP} as extension {YEASTAR_EXT_NUM}.")
        else:# Standalone Local Inbound Proxy Handoff Path (PDF Section 6.1 / 10.2)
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
        while True:time.sleep(1)
   
    finally:
        self.endpoint.libDestroy()

if __name__ == "__main__":
    init_production_database()
    app = EnterpriseSIPApplication()
    app.serve_forever()
