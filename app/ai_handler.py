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
from concurrent.futures import ThreadPoolExecutor

from google import genai
from google.genai import types
from faster_whisper import WhisperModel
import azure.cognitiveservices.speech as speechsdk
import pjsua2 as pj

# Compatibility shim: some pjsua2 Python bindings (or builds) do not expose
# AudioMediaPort. Provide a safe fallback to avoid AttributeError on import or
# class subclassing. Prefer the real pj.AudioMediaPort when available.
if not hasattr(pj, 'AudioMediaPort'):
    # If AudioMedia exists, subclass it so instances behave like audio media.
    if hasattr(pj, 'AudioMedia'):
        class _AudioMediaPortFallback(pj.AudioMedia):
            """Minimal fallback for AudioMediaPort when not present in binding."""
            pass
    else:
        # Ultimate fallback: plain object to avoid attribute errors.
        class _AudioMediaPortFallback(object):
            """Non-functional fallback for environments without pjsua2 audio classes."""
            pass
    pj.AudioMediaPort = _AudioMediaPortFallback

from profile_config import AMHARIC_PROFILE

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    handlers=[logging.StreamHandler(sys.stdout)]
)
logger = logging.getLogger("AmharicAiEngine")

# External keys / deployment mode
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
AZURE_SPEECH_KEY = os.getenv("AZURE_SPEECH_KEY")
AZURE_SPEECH_REGION = os.getenv("AZURE_SPEECH_REGION")
MODE = os.getenv("DEPLOYMENT_MODE", "KAMAILIO_LOOPBACK")
YEASTAR_PBX_IP = os.getenv("YEASTAR_PBX_IP")
YEASTAR_EXT_NUM = os.getenv("YEASTAR_EXT_NUM", "700")
YEASTAR_PASSWORD = os.getenv("YEASTAR_PASSWORD")

# Database
DB_HOST = os.getenv("DB_HOST", "127.0.0.1")
DB_NAME = os.getenv("DB_NAME", "ai_telephony")
DB_USER = os.getenv("DB_USER", "postgres")
DB_PASSWORD = os.getenv("DB_PASSWORD")

# Real-time audio / ASR tuning (environment-overridable)
AUDIO_QUEUE_MAX = int(os.getenv("AUDIO_QUEUE_MAX", "120"))       # max number of frames in queue
ASR_CHUNK_MS = int(os.getenv("ASR_CHUNK_MS", "400"))            # target chunk size for ASR (ms)
ASR_WORKERS = int(os.getenv("ASR_WORKERS", "2"))                # number of inference worker threads
VAD_ENERGY_THRESHOLD = float(os.getenv("VAD_ENERGY_THRESHOLD", "500.0"))  # energy threshold for simple VAD
PJSUA_JB_MIN_MS = int(os.getenv("PJSUA_JB_MIN_MS", "20"))
PJSUA_JB_MAX_MS = int(os.getenv("PJSUA_JB_MAX_MS", "60"))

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
        # Bounded queue for audio frames delivered from the media bridge
        self.audio_queue = queue.Queue(maxsize=AUDIO_QUEUE_MAX)
        # Reference to any created AudioMediaPort
        self.audio_port = None
        # Counters and bookkeeping
        self.audio_dropped = 0
        self.frames_processed = 0
        # Executor for ASR workers (set when pipeline starts)
        self.executor = None
        # Event to signal shutdown to consumer threads
        self.shutdown_event = threading.Event()
        # Expected sample rate for the port (Hz)
        self.sample_rate = 16000

# If the pjsua2 binding provides AudioMediaPort, create a subclass that
# forwards received frames into the call's container queue for processing by
# the transcription/ML pipeline. Keep the handlers short — heavy work must be
# offloaded to another thread.
if hasattr(pj, 'AudioMediaPort') and hasattr(pj.AudioMediaPort, 'createPort'):
    class ProductionAudioMediaPort(pj.AudioMediaPort):
        def __init__(self, container: CallSessionContainer, name: str = "ai_audio_port"):
            # Do not call complex pjsua2 init functions here; createPort will be
            # used after constructing the object.
            self.container = container
            self.name = name

        def onFrameReceived(self, frame):
            try:
                # frame.buf may be a pj.ByteVector — convert to bytes safely.
                if hasattr(frame, 'size') and frame.size > 0:
                    try:
                        data = bytes(frame.buf[:frame.size])
                    except Exception:
                        # Fallback if ByteVector doesn't support slicing
                        data = bytes(frame.buf)
                    # Non-blocking put to avoid blocking the audio thread
                    try:
                        self.container.audio_queue.put_nowait(data)
                    except Exception:
                        # If queue is full or closed, drop the frame
                        pass
            except Exception as e:
                logger.debug("onFrameReceived exception: %s", e)

        def onFrameRequested(self, frame):
            # Not producing custom audio; leave buffer unchanged or provide
            # silence. Keep this function extremely lightweight.
            frame.type = pj.PJMEDIA_FRAME_TYPE_AUDIO
            # Optionally fill silence if required by downstream consumers.
            try:
                if hasattr(frame, 'size') and frame.size > 0:
                    # Attempt to assign zeros to the buffer.
                    try:
                        frame.buf.assign(b"\x00" * frame.size)
                    except Exception:
                        # Last-resort: ignore if assignment unsupported.
                        pass
            except Exception:
                pass
else:
    # Provide a no-op placeholder so code can still reference the name.
    ProductionAudioMediaPort = None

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
                    # Signal consumer/worker threads to stop
                    try:
                        self.container.shutdown_event.set()
                    except Exception:
                        pass
                # Attempt graceful executor shutdown
                try:
                    if self.container.executor:
                        self.container.executor.shutdown(wait=False)
                except Exception:
                    pass
                # Cleanup any attached audio port
                try:
                    if getattr(self.container, 'audio_port', None):
                        try:
                            # Stop any transmits; this is best-effort and may vary by binding
                            self.container.audio_port.delete()
                        except Exception:
                            pass
                        self.container.audio_port = None
                except Exception:
                    pass
                self._db_log_call_end()

    def onCallMediaState(self, prm: pj.OnCallMediaStateParam):
        info = self.getInfo()
        for i in range(len(info.media)):
            if info.media[i].type == pj.PJMEDIA_TYPE_AUDIO and self.getMedia(i):
                audio_media = pj.AudioMedia.typecastFromMedia(self.getMedia(i))
                if self.container:
                    logger.info("Audio media established for call %s", self.unique_id)
                    # If the binding supports AudioMediaPort, create and wire it
                    if ProductionAudioMediaPort is not None:
                        try:
                            port = ProductionAudioMediaPort(self.container)
                            fmt = pj.MediaFormatAudio()
                            fmt.init(pj.PJMEDIA_FORMAT_PCM, 16000, 1, 20000, 16)
                            port.createPort(port.name, fmt)
                            # Wire the port to the call's audio media in both directions
                            port.startTransmit(audio_media)
                            audio_media.startTransmit(port)
                            self.container.audio_port = port
                            logger.info("Attached AudioMediaPort to call %s", self.unique_id)
                        except Exception as e:
                            logger.error("Failed to create/wire AudioMediaPort: %s", e)
                    else:
                        logger.info("AudioMediaPort not available in this pjsua2 build; continuing without port attachment.")

    def _execute_amharic_pipeline(self, container: CallSessionContainer):
        """Main per-call pipeline: starts ASR worker pool and a consumer that
        batches frames from the media bridge and submits them for transcription.
        """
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

        # Create an executor for ASR inference and start the consumer thread
        executor = ThreadPoolExecutor(max_workers=ASR_WORKERS)
        container.executor = executor
        consumer_thread = threading.Thread(target=self._audio_consumer, args=(container, executor), daemon=True)
        consumer_thread.start()

        logger.info("Channel connection established. Streaming welcome greeting to user RTP target.")
        result = session_synthesizer.speak_text_async(greeting).get()
        if result.reason == speechsdk.ResultReason.SynthesizingAudioCompleted:
            raw_pcm = result.audio_data
            # Playback via AudioMediaPlayer as a best-effort; avoid blocking critical threads.
            try:
                player = pj.AudioMediaPlayer()
                tmp = tempfile.NamedTemporaryFile(suffix=".raw", delete=False)
                tmp.write(raw_pcm)
                tmp.close()
                player.create(tmp.name, pj.PJMEDIA_FILE_NO_LOOP)
                info = self.getInfo()
                for i in range(len(info.media)):
                    if info.media[i].type == pj.PJMEDIA_TYPE_AUDIO and self.getMedia(i):
                        audio_media = pj.AudioMedia.typecastFromMedia(self.getMedia(i))
                        audio_media.startTransmit(player)
                        # Do not block pipeline for long: spawn a short waiter
                        def _player_wait_and_stop(am, pl, duration):
                            try:
                                time.sleep(duration)
                                am.stopTransmit(pl)
                            except Exception:
                                pass
                            finally:
                                try:
                                    pl.delete()
                                except Exception:
                                    pass
                        duration = max(0.05, len(raw_pcm) / (container.sample_rate * 2))
                        threading.Thread(target=_player_wait_and_stop, args=(audio_media, player, duration), daemon=True).start()
                        break
            except Exception as e:
                logger.error("Greeting playback failed: %s", e)
            finally:
                try:
                    os.unlink(tmp.name)
                except Exception:
                    pass

        logger.info("Real-time audio pipeline started (consumer + %d worker(s)).", ASR_WORKERS)

    def _audio_consumer(self, container: CallSessionContainer, executor: ThreadPoolExecutor):
        """Batch incoming frames from the container.audio_queue into fixed-size
        chunks and submit to the ASR worker pool. Uses a simple energy VAD to
        skip silent chunks.
        """
        target_bytes = int(container.sample_rate * (ASR_CHUNK_MS / 1000.0) * 2)
        buffer = bytearray()
        while container.is_running and not container.shutdown_event.is_set():
            try:
                data = container.audio_queue.get(timeout=0.2)
            except queue.Empty:
                # If no data, attempt to flush small buffered remainder
                if len(buffer) >= target_bytes:
                    chunk = bytes(buffer[:target_bytes])
                    buffer = buffer[target_bytes:]
                    if self._energy_vad(chunk):
                        executor.submit(self._transcribe_chunk, chunk, container)
                continue
            # Append frame, handling bounded queue drops already tracked in onFrameReceived
            buffer.extend(data)
            # While we have enough for a chunk, submit
            while len(buffer) >= target_bytes:
                chunk = bytes(buffer[:target_bytes])
                buffer = buffer[target_bytes:]
                if self._energy_vad(chunk):
                    try:
                        executor.submit(self._transcribe_chunk, chunk, container)
                    except Exception as e:
                        logger.error("Failed to submit ASR task: %s", e)
        # Drain any final buffered audio
        if len(buffer) > 0 and self._energy_vad(bytes(buffer)):
            try:
                executor.submit(self._transcribe_chunk, bytes(buffer), container)
            except Exception as e:
                logger.error("Failed to submit final ASR task: %s", e)

    def _energy_vad(self, chunk_bytes: bytes) -> bool:
        try:
            arr = np.frombuffer(chunk_bytes, dtype=np.int16)
            if arr.size == 0:
                return False
            energy = float(np.mean(np.abs(arr)))
            return energy >= VAD_ENERGY_THRESHOLD
        except Exception:
            return True

    def _transcribe_chunk(self, chunk_bytes: bytes, container: CallSessionContainer):
        """Worker that runs ASR on a single chunk. Converts PCM bytes to the
        model's expected numpy array format and logs the transcription.
        """
        try:
            # Convert to float32 in [-1, 1]
            audio = np.frombuffer(chunk_bytes, dtype=np.int16).astype(np.float32) / 32768.0
            # faster-whisper expects float32 PCM at correct sample rate.
            try:
                segments, info = whisper_model.transcribe(audio, beam_size=5, language='am')
                # Assemble text from segments if possible
                text = ''
                if hasattr(segments, '__iter__'):
                    pieces = []
                    for s in segments:
                        try:
                            pieces.append(getattr(s, 'text', str(s)))
                        except Exception:
                            pieces.append(str(s))
                    text = ' '.join(pieces)
                else:
                    text = str(segments)
                logger.info("ASR (%s): %s", container.call_id, text)
            except Exception as e:
                # Best-effort fallback to a single-call transcribe
                try:
                    result = whisper_model.transcribe(audio)
                    logger.info("ASR fallback (%s): %s", container.call_id, str(result))
                except Exception as inner:
                    logger.error("ASR failed for %s: %s / %s", container.call_id, e, inner)
        except Exception as e:
            logger.error("Error in _transcribe_chunk: %s", e)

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
        # Media tuning for lower latency (guarded by attribute presence)
        try:
            if hasattr(self.ep_config, 'medConfig'):
                # Set conservative jitter buffer limits; tune via env vars
                try:
                    self.ep_config.medConfig.jb_min = PJSUA_JB_MIN_MS
                    self.ep_config.medConfig.jb_max = PJSUA_JB_MAX_MS
                except Exception:
                    # Some bindings expose different attributes; ignore failures
                    logger.debug("Could not set medConfig jitter buffer params on this pjsua2 build.")
        except Exception:
            pass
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
