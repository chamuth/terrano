"""
Plays the Ambience nodes' preview sounds in the Real view (QtSpatialAudio), following the camera.

The mix comes from src/preview/ambience_mix.py; this module only turns voices into sounds: an ambient
(non-positional) sound per zone bed and a spatial sound per positional voice, gains eased over
GAIN_EASE seconds, sounds dropped after IDLE_DROP seconds of silence. Sound only plays while the Real view
is shown, the window is active and the toolbar's Sound toggle is on (otherwise its sounds are dropped). Samples are read through the asset
library (common content, mods, the project) and copied to the cache folder, since Qt plays files only.
"""
import hashlib
import os

from PyQt6.QtCore import Qt, QObject, QTimer, QUrl, QStandardPaths, QElapsedTimer
from PyQt6.QtGui import QVector3D, QQuaternion, QGuiApplication

TICK_MS = 50
GAIN_EASE = 0.6
IDLE_DROP = 4.0

_sample_files = {}


def sample_file(vpath):
    """Local file for a sample: a path on disk as is, else a virtual path copied out of the asset library
    into the cache folder. None when it can't be found."""
    vpath = str(vpath or "").strip()
    if not vpath:
        return None
    if os.path.isfile(vpath):
        return vpath
    if vpath in _sample_files and os.path.isfile(_sample_files[vpath]):
        return _sample_files[vpath]
    from src.ui.asset_service import AssetService
    svc = AssetService.instance()
    if svc is None or not svc.scanned:
        return None
    try:
        data = svc.catalog.vfs.read(vpath.lstrip("/"))
    except Exception:
        data = None
    if not data:
        return None
    folder = os.path.join(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.CacheLocation)
                          or os.path.expanduser("~/.terrano_cache"), "sounds")
    os.makedirs(folder, exist_ok=True)
    ext = os.path.splitext(vpath)[1].lower() or ".ogg"
    path = os.path.join(folder, hashlib.sha1(vpath.lower().encode("utf-8")).hexdigest()[:16] + ext)
    if not os.path.exists(path) or os.path.getsize(path) != len(data):
        with open(path, "wb") as f:
            f.write(data)
    _sample_files[vpath] = path
    return path


def to_qt(p):
    """BeamNG frame (x east, y north, z up) -> QtSpatialAudio's (x right, y up, -z forward)."""
    return QVector3D(float(p[0]), float(p[2]), -float(p[1]))


class _Sound:
    def __init__(self, obj, sample):
        self.obj, self.sample = obj, sample
        self.gain = 0.0
        self.target = 0.0
        self.idle = 0.0


class AmbiencePlayer(QObject):
    """Owned by EditorWindow; `entities_fn()` gives the enabled Ambience nodes."""

    def __init__(self, editor, entities_fn, parent=None):
        super().__init__(parent)
        self.editor = editor
        self.entities_fn = entities_fn
        self.enabled = False
        self.volume = 0.7
        self.engine = None
        self.listener = None
        self.error = None
        self._sounds = {}
        self._mixer = None
        self._mixer_key = None
        self._clock = QElapsedTimer()
        self.timer = QTimer(self)
        self.timer.setInterval(TICK_MS)
        self.timer.timeout.connect(self._tick)

    # -- control ---------------------------------------------------------------------------------
    def set_enabled(self, on):
        self.enabled = bool(on)
        if self.enabled:
            if not self._ensure_engine():
                self.enabled = False
                return False
            self._clock.restart()
            self.timer.start()
        else:
            self.timer.stop()
            self._clear()
        return True

    def set_volume(self, v):
        self.volume = max(0.0, min(1.0, float(v)))
        if self.engine is not None:
            self.engine.setMasterVolume(self.volume)

    def invalidate(self):
        """Ambience data or settings changed: rebuild the mix on the next tick."""
        self._mixer_key = None

    def shutdown(self):
        """Stop and free the audio engine now (letting it be destroyed during interpreter teardown, after
        the window, crashed the process)."""
        self.timer.stop()
        self.enabled = False
        self._clear()
        if self.engine is not None:
            from PyQt6 import sip
            self.engine.stop()
            sip.delete(self.engine)
            self.engine = self.listener = None

    def _ensure_engine(self):
        if self.engine is not None:
            return True
        try:
            from PyQt6.QtSpatialAudio import QAudioEngine, QAudioListener
            self.engine = QAudioEngine(self)
            self.engine.setDistanceScale(QAudioEngine.DistanceScaleMeter)
            self.engine.setMasterVolume(self.volume)
            self.listener = QAudioListener(self.engine)
            self.engine.start()
        except Exception as e:      # no QtSpatialAudio or no audio device
            self.engine, self.error = None, str(e)
            return False
        return True

    def _clear(self):
        for s in self._sounds.values():
            s.obj.stop()
            s.obj.deleteLater()
        self._sounds.clear()

    # -- mixing ----------------------------------------------------------------------------------
    def _active(self):
        ed = self.editor
        rv = getattr(ed, "real_viewport", None)
        return (self.enabled and rv is not None and getattr(ed, "view_mode", "") == "real" and rv.isVisible()
                and QGuiApplication.applicationState() == Qt.ApplicationState.ApplicationActive)

    def _mixer_for(self, ents, size):
        key = (float(size),) + tuple(
            (e.id, id(e.ambience), tuple(e.preview_sound(k) for k in ("Field", "Forest", "Forest River", "Hill",
                                                                     "Mountain", "Coast", "Town", "Wind", "River",
                                                                     "Shore")),
             e.get_property("Shore Reference Distance"), e.get_property("Shore Max Distance")) for e in ents)
        if key != self._mixer_key:
            from src.preview.ambience_mix import AmbienceMixer
            rv = self.editor.real_viewport
            self._mixer = AmbienceMixer(ents, size, height_fn=rv.height_at)
            self._mixer_key = key
        return self._mixer

    def _tick(self):
        dt = min(self._clock.restart() / 1000.0, 0.25)
        if not self._active():
            # Drop the sounds (they fade back in); QAudioEngine.setPaused(True) crashes in Qt 6.10 when
            # nothing is playing, so the engine itself is never paused
            if self._sounds:
                self._clear()
            return
        ents = [e for e in self.entities_fn() if getattr(e, "ambience", None) is not None]
        rv = self.editor.real_viewport
        size = float(getattr(getattr(self.editor, "render_data", None), "scale", 0) or
                     self.editor.root_terrain.get_property("Size"))
        cam = rv.camera
        eye = cam.eye()
        voices = self._mixer_for(ents, size).voices(eye) if ents else []
        # Listener: forward along the view, up = z
        fwd = cam.forward()
        self.listener.setPosition(to_qt(eye))
        f = to_qt(fwd)
        if f.length() > 1e-6:
            self.listener.setRotation(QQuaternion.fromDirection(-f.normalized(), QVector3D(0.0, 1.0, 0.0)))
        seen = set()
        for v in voices:
            s = self._sounds.get(v.key)
            if s is not None and s.sample != v.sample:
                self._drop(v.key)
                s = None
            if s is None:
                if v.gain <= 1e-3:
                    continue
                s = self._create(v)
                if s is None:
                    continue
                self._sounds[v.key] = s
            seen.add(v.key)
            s.target = v.gain
            if v.pos is not None:
                s.obj.setPosition(to_qt(v.pos))
        k = min(1.0, dt / GAIN_EASE)
        for key in list(self._sounds):
            s = self._sounds[key]
            if key not in seen:
                s.target = 0.0
            s.gain += (s.target - s.gain) * k
            s.obj.setVolume(max(0.0, s.gain))
            s.idle = s.idle + dt if s.gain < 1e-3 and s.target < 1e-3 else 0.0
            if s.idle > IDLE_DROP:
                self._drop(key)

    def _create(self, v):
        path = sample_file(v.sample)
        if path is None:
            return None
        from PyQt6.QtSpatialAudio import QSpatialSound, QAmbientSound
        if v.pos is None:
            obj = QAmbientSound(self.engine)
        else:
            obj = QSpatialSound(self.engine)
            obj.setDistanceModel(QSpatialSound.DistanceModel.ManualAttenuation)
            obj.setManualAttenuation(1.0)        # the mixer sets the loudness
            obj.setPosition(to_qt(v.pos))
        obj.setSource(QUrl.fromLocalFile(path))
        obj.setLoops(-1)
        obj.setVolume(0.0)
        obj.play()
        return _Sound(obj, v.sample)

    def _drop(self, key):
        s = self._sounds.pop(key, None)
        if s is not None:
            s.obj.stop()
            s.obj.deleteLater()


class SamplePreview(QObject):
    """One-shot listening to a sample (the Inspector's play button on sound fields)."""

    _instance = None

    @classmethod
    def instance(cls):
        if cls._instance is None:
            cls._instance = SamplePreview()
        return cls._instance

    def __init__(self):
        super().__init__()
        self.player = None
        self.current = None

    def toggle(self, vpath):
        """Play `vpath`, or stop if it is playing. Returns True while playing."""
        from PyQt6.QtMultimedia import QMediaPlayer, QAudioOutput
        if self.player is None:
            self.player = QMediaPlayer(self)
            self.output = QAudioOutput(self)
            self.output.setVolume(0.8)
            self.player.setAudioOutput(self.output)
        if self.current == vpath and self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.stop()
            self.current = None
            return False
        path = sample_file(vpath)
        if path is None:
            return False
        self.player.setSource(QUrl.fromLocalFile(path))
        self.player.play()
        self.current = vpath
        return True
