package local.screenlens.android;

import android.annotation.SuppressLint;
import android.media.AudioFormat;
import android.media.AudioRecord;
import android.media.MediaRecorder;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** Bounded mono PCM at 16 kHz, attached to the next accepted camera frame. */
final class CaptionMicrophone {
    private static final int RATE = 16_000;
    private final ExecutorService worker = Executors.newSingleThreadExecutor(task -> new Thread(task, "Classroom captions"));
    private final byte[] pending = new byte[16_000];
    private int count;
    private int generation;
    private boolean running;

    synchronized void setActive(boolean active, Runnable failure) {
        if (active == running) return;
        running = active;
        int id = ++generation;
        count = 0;
        if (active) worker.execute(() -> capture(id, failure));
    }

    synchronized void close() {
        running = false;
        generation++;
        count = 0;
        worker.shutdown();
    }

    private synchronized boolean current(int id) {
        return running && generation == id;
    }

    // The activity checks RECORD_AUDIO before passing an enabled microphone.
    @SuppressLint("MissingPermission")
    private void capture(int id, Runnable failure) {
        AudioRecord recorder = null;
        try {
            if (!current(id)) return;
            int minimum = AudioRecord.getMinBufferSize(RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT);
            if (minimum <= 0) throw new IllegalStateException();
            recorder = new AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION, RATE, AudioFormat.CHANNEL_IN_MONO,
                    AudioFormat.ENCODING_PCM_16BIT, Math.max(2_560, minimum));
            recorder.startRecording();
            if (recorder.getRecordingState() != AudioRecord.RECORDSTATE_RECORDING) throw new IllegalStateException();
            short[] samples = new short[320];
            byte[] bytes = new byte[samples.length * 2];
            ByteBuffer le = ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN);
            while (current(id)) {
                int n = recorder.read(samples, 0, samples.length);
                if (n <= 0) throw new IllegalStateException();
                le.asShortBuffer().put(samples, 0, n);
                synchronized (this) {
                    if (!current(id)) return;
                    int length = n * 2;
                    int keep = Math.min(count, pending.length - length);
                    if (keep < count) System.arraycopy(pending, count - keep, pending, 0, keep);
                    System.arraycopy(bytes, 0, pending, keep, length);
                    count = keep + length;
                }
            }
        } catch (RuntimeException e) {
            synchronized (this) {
                if (!current(id)) return;
                running = false;
                count = 0;
            }
            failure.run();
        } finally {
            if (recorder != null) {
                if (recorder.getRecordingState() == AudioRecord.RECORDSTATE_RECORDING) recorder.stop();
                recorder.release();
            }
        }
    }

    synchronized byte[] pack(byte[] video) {
        if (!running || count == 0) return video;
        if (video.length + count + 7 > 12_000_000) {count=0; return video;}
        ByteBuffer packet = ByteBuffer.allocate(video.length + count + 7);
        packet.put(new byte[]{'S','L','C','A','1'}).putShort((short)count).put(pending,0,count).put(video);
        count = 0;
        return packet.array();
    }
}
