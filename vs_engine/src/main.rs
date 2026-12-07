use cpal::traits::{DeviceTrait, HostTrait, StreamTrait};
use cpal::{SampleFormat, Stream, StreamConfig};
use serde::{Deserialize, Serialize};
use std::fs::File;
use std::io::{self, BufRead, Write};
use std::path::Path;
use std::sync::atomic::{AtomicBool, AtomicU32, AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::Duration;
use symphonia::core::audio::SampleBuffer;
use symphonia::core::codecs::DecoderOptions;
use symphonia::core::errors::Error as SymphoniaError;
use symphonia::core::formats::FormatOptions;
use symphonia::core::io::MediaSourceStream;
use symphonia::core::meta::MetadataOptions;
use symphonia::core::probe::Hint;

#[derive(Debug, Deserialize)]
#[serde(tag = "cmd", rename_all = "snake_case")]
enum Command {
    ListDevices,
    SelectDevice {
        name: String,
    },
    LoadTracks {
        tracks: Vec<TrackSpec>,
    },
    Play,
    Pause,
    Stop,
    Seek {
        ms: u64,
    },
    SetTrack {
        id: String,
        volume: Option<f32>,
        pan: Option<f32>,
        mute: Option<bool>,
        solo: Option<bool>,
        out_ch: Option<usize>,
        out_mode: Option<String>,
    },
    SetMaster {
        volume: f32,
    },
    Quit,
}

#[derive(Debug, Deserialize, Clone)]
struct TrackSpec {
    id: String,
    name: String,
    path: String,
    #[serde(default = "default_one")]
    volume: f32,
    #[serde(default)]
    pan: f32,
    #[serde(default)]
    mute: bool,
    #[serde(default)]
    solo: bool,
    #[serde(default)]
    out_ch: usize,
    #[serde(default = "default_stereo")]
    out_mode: String, // "stereo" (pair out_ch, out_ch+1) or "mono" (single out_ch)
}

fn default_one() -> f32 {
    1.0
}
fn default_stereo() -> String {
    "stereo".to_string()
}

#[derive(Debug, Serialize)]
struct DeviceInfo {
    name: String,
    channels: u16,
    sample_rate: u32,
    is_default: bool,
    host: String,
}

#[derive(Debug, Serialize)]
struct TrackLoadedInfo {
    id: String,
    name: String,
    frames: usize,
    duration_ms: u64,
    out_ch: usize,
    out_mode: String,
}

struct AtomicTrack {
    id: String,
    #[allow(dead_code)]
    name: String,
    // Interleaved stereo f32 PCM resampled to hardware sample rate (L0, R0, L1, R1, ...)
    pcm: Vec<f32>,
    frames: usize,
    volume: AtomicU32,   // f32 bits
    pan: AtomicU32,      // f32 bits (-1.0 .. 1.0)
    mute: AtomicBool,
    solo: AtomicBool,
    out_ch: AtomicUsize,   // 0-based hardware output channel
    out_mode: AtomicUsize, // 0 = stereo pair, 1 = mono single channel
    peak: AtomicU32,       // f32 bits for VU meter
}

impl AtomicTrack {
    fn from_spec(spec: &TrackSpec, pcm: Vec<f32>) -> Self {
        let frames = pcm.len() / 2;
        Self {
            id: spec.id.clone(),
            name: spec.name.clone(),
            pcm,
            frames,
            volume: AtomicU32::new(spec.volume.clamp(0.0, 2.0).to_bits()),
            pan: AtomicU32::new(spec.pan.clamp(-1.0, 1.0).to_bits()),
            mute: AtomicBool::new(spec.mute),
            solo: AtomicBool::new(spec.solo),
            out_ch: AtomicUsize::new(spec.out_ch),
            out_mode: AtomicUsize::new(if spec.out_mode == "mono" { 1 } else { 0 }),
            peak: AtomicU32::new(0.0f32.to_bits()),
        }
    }
}

struct SharedState {
    playing: AtomicBool,
    playhead_frame: AtomicU64,
    total_frames: AtomicU64,
    sample_rate: AtomicU32,
    out_channels: AtomicUsize,
    master_volume: AtomicU32,
    // Swapped atomically via Mutex only on track load; audio callback uses try_lock() for zero blocking!
    tracks: Mutex<Arc<Vec<Arc<AtomicTrack>>>>,
}

impl SharedState {
    fn new() -> Self {
        Self {
            playing: AtomicBool::new(false),
            playhead_frame: AtomicU64::new(0),
            total_frames: AtomicU64::new(0),
            sample_rate: AtomicU32::new(48000),
            out_channels: AtomicUsize::new(2),
            master_volume: AtomicU32::new(1.0f32.to_bits()),
            tracks: Mutex::new(Arc::new(Vec::new())),
        }
    }
}

fn emit_json(val: &serde_json::Value) {
    let stdout = io::stdout();
    let mut handle = stdout.lock();
    if let Ok(line) = serde_json::to_string(val) {
        let _ = writeln!(handle, "{}", line);
        let _ = handle.flush();
    }
}

fn get_host() -> cpal::Host {
    #[cfg(all(target_os = "windows", feature = "asio"))]
    {
        if let Ok(host) = cpal::host_from_id(cpal::HostId::Asio) {
            if host.output_devices().map(|mut d| d.next().is_some()).unwrap_or(false) {
                return host;
            }
        }
    }
    cpal::default_host()
}

fn enumerate_output_devices() -> Vec<DeviceInfo> {
    let host = get_host();
    let host_name = format!("{:?}", host.id());
    let default_name = host
        .default_output_device()
        .and_then(|d| d.name().ok())
        .unwrap_or_default();

    let mut list = Vec::new();
    if let Ok(devices) = host.output_devices() {
        for dev in devices {
            let name = match dev.name() {
                Ok(n) => n,
                Err(_) => continue,
            };
            let (channels, sample_rate) = if let Ok(configs) = dev.supported_output_configs() {
                let mut best_ch = 2u16;
                let mut best_sr = 48000u32;
                for cfg in configs {
                    if cfg.channels() >= best_ch {
                        best_ch = cfg.channels();
                        let max_sr = cfg.max_sample_rate().0;
                        let min_sr = cfg.min_sample_rate().0;
                        if 48000 >= min_sr && 48000 <= max_sr {
                            best_sr = 48000;
                        } else if 44100 >= min_sr && 44100 <= max_sr {
                            best_sr = 44100;
                        } else {
                            best_sr = max_sr;
                        }
                    }
                }
                (best_ch, best_sr)
            } else if let Ok(def) = dev.default_output_config() {
                (def.channels(), def.sample_rate().0)
            } else {
                (2, 48000)
            };

            list.push(DeviceInfo {
                is_default: name == default_name,
                name,
                channels,
                sample_rate,
                host: host_name.clone(),
            });
        }
    }
    list
}

fn decode_audio_to_stereo_f32(path_str: &str, target_sr: u32) -> Result<Vec<f32>, String> {
    let path = Path::new(path_str);
    let file = File::open(path).map_err(|e| format!("Erro ao abrir '{}': {}", path_str, e))?;
    let mss = MediaSourceStream::new(Box::new(file), Default::default());

    let mut hint = Hint::new();
    if let Some(ext) = path.extension().and_then(|e| e.to_str()) {
        hint.with_extension(ext);
    }

    let probed = symphonia::default::get_probe()
        .format(&hint, mss, &FormatOptions::default(), &MetadataOptions::default())
        .map_err(|e| format!("Formato não suportado '{}': {}", path_str, e))?;

    let mut format = probed.format;
    let track = format
        .default_track()
        .ok_or_else(|| format!("Nenhuma faixa de áudio em '{}'", path_str))?;

    let src_sr = track.codec_params.sample_rate.unwrap_or(44100);
    let src_channels = track
        .codec_params
        .channels
        .map(|c| c.count())
        .unwrap_or(2);
    let track_id = track.id;

    let mut decoder = symphonia::default::get_codecs()
        .make(&track.codec_params, &DecoderOptions::default())
        .map_err(|e| format!("Erro no decoder '{}': {}", path_str, e))?;

    let mut stereo_src: Vec<f32> = Vec::new();
    let mut sample_buf: Option<SampleBuffer<f32>> = None;

    loop {
        let packet = match format.next_packet() {
            Ok(p) => p,
            Err(SymphoniaError::IoError(_)) => break,
            Err(SymphoniaError::ResetRequired) => {
                decoder.reset();
                continue;
            }
            Err(_) => break,
        };
        if packet.track_id() != track_id {
            continue;
        }
        let decoded = match decoder.decode(&packet) {
            Ok(d) => d,
            Err(SymphoniaError::DecodeError(_)) => continue,
            Err(_) => break,
        };

        let spec = *decoded.spec();
        let ch = spec.channels.count().max(1);
        let frames = decoded.frames();
        if sample_buf.is_none() || sample_buf.as_ref().unwrap().capacity() < frames * ch {
            sample_buf = Some(SampleBuffer::<f32>::new(frames as u64, spec));
        }
        let buf = sample_buf.as_mut().unwrap();
        buf.copy_interleaved_ref(decoded);
        let samples = buf.samples();

        if ch == 1 {
            stereo_src.reserve(frames * 2);
            for &s in samples.iter().take(frames) {
                stereo_src.push(s);
                stereo_src.push(s);
            }
        } else {
            stereo_src.reserve(frames * 2);
            for f in 0..frames {
                let base = f * ch;
                stereo_src.push(samples[base]);
                stereo_src.push(samples[base + 1]);
            }
        }
    }

    let _ = src_channels;

    // Resample to target hardware sample rate if needed (linear interpolation, fast & clean)
    if src_sr == target_sr || stereo_src.is_empty() {
        return Ok(stereo_src);
    }

    let src_frames = stereo_src.len() / 2;
    let ratio = src_sr as f64 / target_sr as f64;
    let dst_frames = ((src_frames as f64) / ratio).round() as usize;
    let mut out = Vec::with_capacity(dst_frames * 2);

    for i in 0..dst_frames {
        let pos = i as f64 * ratio;
        let idx = pos.floor() as usize;
        let frac = (pos - idx as f64) as f32;
        let idx_next = (idx + 1).min(src_frames - 1);

        let l0 = stereo_src[idx * 2];
        let r0 = stereo_src[idx * 2 + 1];
        let l1 = stereo_src[idx_next * 2];
        let r1 = stereo_src[idx_next * 2 + 1];

        out.push(l0 + (l1 - l0) * frac);
        out.push(r0 + (r1 - r0) * frac);
    }

    Ok(out)
}

#[inline]
fn soft_clip(x: f32) -> f32 {
    if x > 1.0 || x < -1.0 {
        x.tanh()
    } else {
        x
    }
}

fn mix_into_buffer(state: &SharedState, out_f32: &mut [f32], channels: usize, local_tracks: &mut Arc<Vec<Arc<AtomicTrack>>>) {
    // Non-blocking check for updated track list
    if let Ok(guard) = state.tracks.try_lock() {
        if !Arc::ptr_eq(&*guard, local_tracks) {
            *local_tracks = Arc::clone(&*guard);
        }
    }

    out_f32.fill(0.0);

    if !state.playing.load(Ordering::Relaxed) || local_tracks.is_empty() {
        return;
    }

    let total_frames = state.total_frames.load(Ordering::Relaxed) as usize;
    if total_frames == 0 {
        state.playing.store(false, Ordering::Relaxed);
        return;
    }

    let frames_in_buf = out_f32.len() / channels;
    let start_frame = state.playhead_frame.load(Ordering::Relaxed) as usize;
    if start_frame >= total_frames {
        state.playing.store(false, Ordering::Relaxed);
        return;
    }

    let frames_to_render = frames_in_buf.min(total_frames - start_frame);
    let master = f32::from_bits(state.master_volume.load(Ordering::Relaxed));
    let any_solo = local_tracks.iter().any(|t| t.solo.load(Ordering::Relaxed));

    for track in local_tracks.iter() {
        let is_solo = track.solo.load(Ordering::Relaxed);
        let is_mute = track.mute.load(Ordering::Relaxed);
        if (any_solo && !is_solo) || (!any_solo && is_mute) {
            track.peak.store(0.0f32.to_bits(), Ordering::Relaxed);
            continue;
        }
        if start_frame >= track.frames {
            track.peak.store(0.0f32.to_bits(), Ordering::Relaxed);
            continue;
        }

        let vol = f32::from_bits(track.volume.load(Ordering::Relaxed)) * master;
        let pan = f32::from_bits(track.pan.load(Ordering::Relaxed));
        let out_ch = track.out_ch.load(Ordering::Relaxed) % channels;
        let out_mode = track.out_mode.load(Ordering::Relaxed);

        let gain_l = if pan > 0.0 { vol * (1.0 - pan) } else { vol };
        let gain_r = if pan < 0.0 { vol * (1.0 + pan) } else { vol };

        let tr_frames = frames_to_render.min(track.frames - start_frame);
        let mut max_peak = 0.0f32;

        if out_mode == 1 {
            // MONO routing to a single discrete physical output channel (e.g. Out 1 = Click, Out 2 = Guia)
            for f in 0..tr_frames {
                let s_idx = (start_frame + f) * 2;
                let mono = 0.5 * (track.pcm[s_idx] + track.pcm[s_idx + 1]) * vol;
                let a = mono.abs();
                if a > max_peak {
                    max_peak = a;
                }
                out_f32[f * channels + out_ch] += mono;
            }
        } else {
            // STEREO pair routing to (out_ch, out_ch + 1)
            let ch_l = out_ch;
            let ch_r = if out_ch + 1 < channels { out_ch + 1 } else { out_ch };
            for f in 0..tr_frames {
                let s_idx = (start_frame + f) * 2;
                let l = track.pcm[s_idx] * gain_l;
                let r = track.pcm[s_idx + 1] * gain_r;
                let a = l.abs().max(r.abs());
                if a > max_peak {
                    max_peak = a;
                }
                let d_base = f * channels;
                out_f32[d_base + ch_l] += l;
                if ch_r != ch_l {
                    out_f32[d_base + ch_r] += r;
                } else {
                    out_f32[d_base + ch_l] += r * 0.5;
                }
            }
        }

        track.peak.store(max_peak.min(1.0).to_bits(), Ordering::Relaxed);
    }

    // Soft-clip master outputs to prevent harsh digital clipping on PA
    for s in out_f32.iter_mut().take(frames_to_render * channels) {
        *s = soft_clip(*s);
    }

    let next_frame = start_frame + frames_to_render;
    state.playhead_frame.store(next_frame as u64, Ordering::Relaxed);
    if next_frame >= total_frames {
        state.playing.store(false, Ordering::Relaxed);
    }
}

fn open_output_stream(
    preferred_name: Option<&str>,
    state: Arc<SharedState>,
) -> Result<(Stream, DeviceInfo), String> {
    let host = get_host();
    let host_name = format!("{:?}", host.id());

    let device = if let Some(target) = preferred_name {
        host.output_devices()
            .map_err(|e| e.to_string())?
            .find(|d| d.name().map(|n| n == target).unwrap_or(false))
            .or_else(|| host.default_output_device())
            .ok_or_else(|| "Nenhuma placa de áudio encontrada.".to_string())?
    } else {
        host.default_output_device()
            .ok_or_else(|| "Nenhuma placa de áudio padrão encontrada.".to_string())?
    };

    let dev_name = device.name().unwrap_or_else(|_| "Saída de Áudio".to_string());

    // Pick highest channel count config (exposes all 4/8/16/32 physical outputs on interfaces!)
    let mut chosen_format = SampleFormat::F32;
    let mut chosen_cfg = device
        .default_output_config()
        .map_err(|e| format!("Erro ao obter config de áudio: {}", e))?;

    if let Ok(configs) = device.supported_output_configs() {
        let mut best_ch = chosen_cfg.channels();
        for range in configs {
            if range.channels() > best_ch && matches!(range.sample_format(), SampleFormat::F32 | SampleFormat::I16) {
                best_ch = range.channels();
                let sr = if 48000 >= range.min_sample_rate().0 && 48000 <= range.max_sample_rate().0 {
                    cpal::SampleRate(48000)
                } else if 44100 >= range.min_sample_rate().0 && 44100 <= range.max_sample_rate().0 {
                    cpal::SampleRate(44100)
                } else {
                    range.max_sample_rate()
                };
                chosen_format = range.sample_format();
                chosen_cfg = range.with_sample_rate(sr);
            }
        }
    } else {
        chosen_format = chosen_cfg.sample_format();
    }

    let channels = chosen_cfg.channels() as usize;
    let sample_rate = chosen_cfg.sample_rate().0;
    state.sample_rate.store(sample_rate, Ordering::Relaxed);
    state.out_channels.store(channels, Ordering::Relaxed);

    let config: StreamConfig = chosen_cfg.into();
    let err_fn = |err: cpal::StreamError| {
        emit_json(&serde_json::json!({ "type": "audio_error", "error": err.to_string() }));
    };

    let stream = match chosen_format {
        SampleFormat::F32 => {
            let st = Arc::clone(&state);
            let mut local_tracks = Arc::new(Vec::new());
            device
                .build_output_stream(
                    &config,
                    move |data: &mut [f32], _| {
                        mix_into_buffer(&st, data, channels, &mut local_tracks);
                    },
                    err_fn,
                    None,
                )
                .map_err(|e| format!("Falha ao abrir stream F32: {}", e))?
        }
        SampleFormat::I16 => {
            let st = Arc::clone(&state);
            let mut local_tracks = Arc::new(Vec::new());
            let mut scratch: Vec<f32> = Vec::new();
            device
                .build_output_stream(
                    &config,
                    move |data: &mut [i16], _| {
                        if scratch.len() != data.len() {
                            scratch.resize(data.len(), 0.0);
                        }
                        mix_into_buffer(&st, &mut scratch, channels, &mut local_tracks);
                        for (dst, &src) in data.iter_mut().zip(scratch.iter()) {
                            *dst = (src.clamp(-1.0, 1.0) * i16::MAX as f32) as i16;
                        }
                    },
                    err_fn,
                    None,
                )
                .map_err(|e| format!("Falha ao abrir stream I16: {}", e))?
        }
        other => {
            return Err(format!("Formato de saída não suportado: {:?}", other));
        }
    };

    stream.play().map_err(|e| format!("Erro ao iniciar stream: {}", e))?;

    Ok((
        stream,
        DeviceInfo {
            name: dev_name,
            channels: channels as u16,
            sample_rate,
            is_default: true,
            host: host_name,
        },
    ))
}

fn main() {
    let state = Arc::new(SharedState::new());
    let mut active_stream: Option<Stream> = None;
    let mut active_device: Option<DeviceInfo> = None;

    // Open default audio output device on startup
    match open_output_stream(None, Arc::clone(&state)) {
        Ok((stream, info)) => {
            active_stream = Some(stream);
            emit_json(&serde_json::json!({
                "type": "ready",
                "device": info,
                "devices": enumerate_output_devices()
            }));
            active_device = Some(info);
        }
        Err(e) => {
            emit_json(&serde_json::json!({
                "type": "ready",
                "warning": e,
                "devices": enumerate_output_devices()
            }));
        }
    }

    // 30ms live position & VU meter ticker thread (zero interference with audio callback)
    let tick_state = Arc::clone(&state);
    let running = Arc::new(AtomicBool::new(true));
    let tick_running = Arc::clone(&running);
    thread::spawn(move || {
        while tick_running.load(Ordering::Relaxed) {
            thread::sleep(Duration::from_millis(33));
            let playing = tick_state.playing.load(Ordering::Relaxed);
            if !playing {
                continue;
            }
            let sr = tick_state.sample_rate.load(Ordering::Relaxed).max(1) as u64;
            let frame = tick_state.playhead_frame.load(Ordering::Relaxed);
            let total = tick_state.total_frames.load(Ordering::Relaxed);
            let pos_ms = (frame * 1000) / sr;
            let dur_ms = (total * 1000) / sr;

            let peaks: Vec<(String, f32)> = if let Ok(g) = tick_state.tracks.try_lock() {
                g.iter()
                    .map(|t| (t.id.clone(), f32::from_bits(t.peak.load(Ordering::Relaxed))))
                    .collect()
            } else {
                Vec::new()
            };

            emit_json(&serde_json::json!({
                "type": "tick",
                "playing": playing,
                "pos_ms": pos_ms,
                "duration_ms": dur_ms,
                "peaks": peaks
            }));
        }
    });

    // Main JSON-lines command loop from Electron stdin
    let stdin = io::stdin();
    for line in stdin.lock().lines() {
        let line = match line {
            Ok(l) => l.trim().to_string(),
            Err(_) => break,
        };
        if line.is_empty() {
            continue;
        }
        let cmd: Command = match serde_json::from_str(&line) {
            Ok(c) => c,
            Err(e) => {
                emit_json(&serde_json::json!({ "type": "error", "error": format!("Comando inválido: {}", e) }));
                continue;
            }
        };

        match cmd {
            Command::ListDevices => {
                emit_json(&serde_json::json!({
                    "type": "devices",
                    "active": active_device,
                    "devices": enumerate_output_devices()
                }));
            }
            Command::SelectDevice { name } => {
                state.playing.store(false, Ordering::Relaxed);
                drop(active_stream.take());
                match open_output_stream(Some(&name), Arc::clone(&state)) {
                    Ok((stream, info)) => {
                        active_stream = Some(stream);
                        emit_json(&serde_json::json!({ "type": "device_selected", "device": info }));
                        active_device = Some(info);
                    }
                    Err(e) => {
                        emit_json(&serde_json::json!({ "type": "error", "error": e }));
                    }
                }
            }
            Command::LoadTracks { tracks } => {
                state.playing.store(false, Ordering::Relaxed);
                state.playhead_frame.store(0, Ordering::Relaxed);
                let sr = state.sample_rate.load(Ordering::Relaxed).max(44100);
                let mut loaded_tracks: Vec<Arc<AtomicTrack>> = Vec::new();
                let mut infos: Vec<TrackLoadedInfo> = Vec::new();
                let mut max_frames = 0usize;
                let mut errors: Vec<String> = Vec::new();

                for spec in tracks {
                    match decode_audio_to_stereo_f32(&spec.path, sr) {
                        Ok(pcm) => {
                            let tr = Arc::new(AtomicTrack::from_spec(&spec, pcm));
                            if tr.frames > max_frames {
                                max_frames = tr.frames;
                            }
                            let dur_ms = (tr.frames as u64 * 1000) / sr as u64;
                            infos.push(TrackLoadedInfo {
                                id: spec.id,
                                name: spec.name,
                                frames: tr.frames,
                                duration_ms: dur_ms,
                                out_ch: spec.out_ch,
                                out_mode: spec.out_mode,
                            });
                            loaded_tracks.push(tr);
                        }
                        Err(e) => errors.push(e),
                    }
                }

                state.total_frames.store(max_frames as u64, Ordering::Relaxed);
                if let Ok(mut g) = state.tracks.lock() {
                    *g = Arc::new(loaded_tracks);
                }

                let total_ms = (max_frames as u64 * 1000) / sr as u64;
                emit_json(&serde_json::json!({
                    "type": "loaded",
                    "sample_rate": sr,
                    "out_channels": state.out_channels.load(Ordering::Relaxed),
                    "duration_ms": total_ms,
                    "tracks": infos,
                    "errors": errors
                }));
            }
            Command::Play => {
                if state.total_frames.load(Ordering::Relaxed) > 0 {
                    if state.playhead_frame.load(Ordering::Relaxed) >= state.total_frames.load(Ordering::Relaxed) {
                        state.playhead_frame.store(0, Ordering::Relaxed);
                    }
                    state.playing.store(true, Ordering::Relaxed);
                }
                emit_json(&serde_json::json!({ "type": "state", "playing": state.playing.load(Ordering::Relaxed) }));
            }
            Command::Pause => {
                state.playing.store(false, Ordering::Relaxed);
                let sr = state.sample_rate.load(Ordering::Relaxed).max(1) as u64;
                let pos_ms = (state.playhead_frame.load(Ordering::Relaxed) * 1000) / sr;
                emit_json(&serde_json::json!({ "type": "state", "playing": false, "pos_ms": pos_ms }));
            }
            Command::Stop => {
                state.playing.store(false, Ordering::Relaxed);
                state.playhead_frame.store(0, Ordering::Relaxed);
                emit_json(&serde_json::json!({ "type": "state", "playing": false, "pos_ms": 0 }));
            }
            Command::Seek { ms } => {
                let sr = state.sample_rate.load(Ordering::Relaxed).max(1) as u64;
                let total = state.total_frames.load(Ordering::Relaxed);
                let target = ((ms * sr) / 1000).min(total);
                state.playhead_frame.store(target, Ordering::Relaxed);
                emit_json(&serde_json::json!({ "type": "seeked", "pos_ms": (target * 1000) / sr }));
            }
            Command::SetTrack {
                id,
                volume,
                pan,
                mute,
                solo,
                out_ch,
                out_mode,
            } => {
                if let Ok(g) = state.tracks.lock() {
                    if let Some(tr) = g.iter().find(|t| t.id == id) {
                        if let Some(v) = volume {
                            tr.volume.store(v.clamp(0.0, 2.0).to_bits(), Ordering::Relaxed);
                        }
                        if let Some(p) = pan {
                            tr.pan.store(p.clamp(-1.0, 1.0).to_bits(), Ordering::Relaxed);
                        }
                        if let Some(m) = mute {
                            tr.mute.store(m, Ordering::Relaxed);
                        }
                        if let Some(s) = solo {
                            tr.solo.store(s, Ordering::Relaxed);
                        }
                        if let Some(c) = out_ch {
                            tr.out_ch.store(c, Ordering::Relaxed);
                        }
                        if let Some(mode) = out_mode {
                            tr.out_mode.store(if mode == "mono" { 1 } else { 0 }, Ordering::Relaxed);
                        }
                    }
                }
            }
            Command::SetMaster { volume } => {
                state
                    .master_volume
                    .store(volume.clamp(0.0, 2.0).to_bits(), Ordering::Relaxed);
            }
            Command::Quit => {
                break;
            }
        }
    }

    running.store(false, Ordering::Relaxed);
    state.playing.store(false, Ordering::Relaxed);
    drop(active_stream);
}
