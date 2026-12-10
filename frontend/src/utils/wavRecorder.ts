/**
 * Browser microphone capture producing valid 16-bit PCM RIFF WAV bytes
 * plus live normalized amplitude levels for waveform visualization.
 */

export interface WavRecordingResult {
  wavBlob: Blob;
  durationSeconds: number;
  sampleRate: number;
}

function encodePcm16Wav(samples: Float32Array, sampleRate: number): Blob {
  const numSamples = samples.length;
  const buffer = new ArrayBuffer(44 + numSamples * 2);
  const view = new DataView(buffer);

  const writeAscii = (offset: number, str: string) => {
    for (let i = 0; i < str.length; i += 1) {
      view.setUint8(offset + i, str.charCodeAt(i));
    }
  };

  writeAscii(0, "RIFF");
  view.setUint32(4, 36 + numSamples * 2, true);
  writeAscii(8, "WAVE");
  writeAscii(12, "fmt ");
  view.setUint32(16, 16, true); // PCM chunk size
  view.setUint16(20, 1, true); // PCM format
  view.setUint16(22, 1, true); // Mono
  view.setUint16(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true); // Byte rate
  view.setUint16(32, 2, true); // Block align
  view.setUint16(34, 16, true); // Bits per sample
  writeAscii(36, "data");
  view.setUint32(40, numSamples * 2, true);

  let offset = 44;
  for (let i = 0; i < numSamples; i += 1) {
    const s = Math.max(-1, Math.min(1, samples[i]));
    view.setInt16(offset, s < 0 ? s * 0x8000 : s * 0x7fff, true);
    offset += 2;
  }
  return new Blob([buffer], { type: "audio/wav" });
}

export class BrowserWavRecorder {
  private stream: MediaStream | null = null;
  private audioCtx: AudioContext | null = null;
  private sourceNode: MediaStreamAudioSourceNode | null = null;
  private processorNode: ScriptProcessorNode | null = null;
  private analyserNode: AnalyserNode | null = null;
  private chunks: Float32Array[] = [];
  private sampleRate = 16000;
  private rafId: number | null = null;

  async start(onLevel?: (levels: number[]) => void): Promise<void> {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      throw new Error(
        "Microphone capture is not supported in this browser context. Use text fallback below."
      );
    }
    this.stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    const AudioCtx =
      window.AudioContext ||
      (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
    this.audioCtx = new AudioCtx({ sampleRate: 16000 });
    this.sampleRate = this.audioCtx.sampleRate;
    this.chunks = [];

    this.sourceNode = this.audioCtx.createMediaStreamSource(this.stream);
    this.analyserNode = this.audioCtx.createAnalyser();
    this.analyserNode.fftSize = 64;
    this.processorNode = this.audioCtx.createScriptProcessor(2048, 1, 1);

    this.processorNode.onaudioprocess = (ev) => {
      const input = ev.inputBuffer.getChannelData(0);
      this.chunks.push(new Float32Array(input));
    };

    this.sourceNode.connect(this.analyserNode);
    this.analyserNode.connect(this.processorNode);
    this.processorNode.connect(this.audioCtx.destination);

    if (onLevel && this.analyserNode) {
      const freq = new Uint8Array(this.analyserNode.frequencyBinCount);
      const tick = () => {
        if (!this.analyserNode) return;
        this.analyserNode.getByteFrequencyData(freq);
        const bars = Array.from({ length: 12 }, (_, idx) => {
          const val = freq[idx % freq.length] ?? 0;
          return Math.max(8, Math.min(40, Math.round((val / 255) * 38) + 6));
        });
        onLevel(bars);
        this.rafId = window.requestAnimationFrame(tick);
      };
      this.rafId = window.requestAnimationFrame(tick);
    }
  }

  async stop(): Promise<WavRecordingResult> {
    if (this.rafId !== null) {
      window.cancelAnimationFrame(this.rafId);
      this.rafId = null;
    }
    if (this.processorNode) {
      this.processorNode.disconnect();
      this.processorNode.onaudioprocess = null;
    }
    if (this.analyserNode) this.analyserNode.disconnect();
    if (this.sourceNode) this.sourceNode.disconnect();
    if (this.stream) {
      this.stream.getTracks().forEach((t) => t.stop());
    }
    if (this.audioCtx) {
      await this.audioCtx.close();
    }

    const totalLen = this.chunks.reduce((acc, c) => acc + c.length, 0);
    const merged = new Float32Array(totalLen);
    let pos = 0;
    for (const c of this.chunks) {
      merged.set(c, pos);
      pos += c.length;
    }

    const durationSeconds = totalLen / this.sampleRate;
    const wavBlob = encodePcm16Wav(merged, this.sampleRate);

    this.stream = null;
    this.audioCtx = null;
    this.sourceNode = null;
    this.processorNode = null;
    this.analyserNode = null;
    this.chunks = [];

    return {
      wavBlob,
      durationSeconds,
      sampleRate: this.sampleRate,
    };
  }
}

export function base64WavToObjectUrl(base64: string): string {
  const binary = atob(base64);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) {
    bytes[i] = binary.charCodeAt(i);
  }
  const blob = new Blob([bytes], { type: "audio/wav" });
  return URL.createObjectURL(blob);
}
