import os

import numpy as np

import transcribe as tr

FOLDER = os.path.join(tr.MODELS, "second-ear")
ENCODER = os.path.join(FOLDER, "encoder-model.int8.onnx")
DECODER = os.path.join(FOLDER, "decoder_joint-model.int8.onnx")
VOCABULARY = os.path.join(FOLDER, "vocab.txt")

RATE, WINDOW, HOP, SIZE, BANDS = 16000, 400, 160, 512, 128
MOST_PIECES_PER_FRAME = 10


class SecondEar(object):
    def __init__(self, threads):
        from faster_whisper.feature_extractor import FeatureExtractor
        self.encoder = open_session(ENCODER, threads)
        self.decoder = open_session(DECODER, 1)
        with open(VOCABULARY, encoding="utf-8") as f:
            self.pieces = [line.rsplit(" ", 1)[0].replace("▁", " ") for line in f.read().splitlines()]
        self.nothing = len(self.pieces) - 1
        shapes = {i.name: i.shape for i in self.decoder.get_inputs()}
        self.at_rest = [np.zeros((shapes[n][0], 1, shapes[n][2]), np.float32)
                        for n in ("input_states_1", "input_states_2")]
        self.bands = FeatureExtractor.get_mel_filters(RATE, SIZE, BANDS).T.astype(np.float32)
        self.window = np.pad(np.hanning(WINDOW), (SIZE - WINDOW) // 2)

    def features(self, sound):
        sharpened = np.append(sound[:1], sound[1:] - 0.97 * sound[:-1])
        padded = np.pad(sharpened, SIZE // 2)
        frames = np.lib.stride_tricks.sliding_window_view(padded, SIZE)[::HOP][:len(sound) // HOP]
        power = np.abs(np.fft.rfft(frames * self.window, SIZE)).astype(np.float32) ** 2
        loudness = np.log(power @ self.bands + 2.0 ** -24)
        even = (loudness - loudness.mean(0)) / (loudness.std(0, ddof=1) + 1e-5)
        return even.T.astype(np.float32)[None]

    def hear(self, sound):
        features = self.features(sound)
        encoded, lengths = self.encoder.run(["outputs", "encoded_lengths"], {
            "audio_signal": features, "length": np.array([features.shape[2]], np.int64)})
        frames, count = encoded[0].T, int(lengths[0])
        state, last, text = self.at_rest, self.nothing, []
        t = here = 0
        while t < count:
            scores, first, second = self.decoder.run(["outputs", "output_states_1", "output_states_2"], {
                "encoder_outputs": frames[t][None, :, None],
                "targets": np.array([[last]], np.int32),
                "target_length": np.array([1], np.int32),
                "input_states_1": state[0], "input_states_2": state[1]})
            scores = scores.reshape(-1)
            piece = int(scores[:self.nothing + 1].argmax())
            step = int(scores[self.nothing + 1:].argmax())
            if piece != self.nothing:
                state, last, here = (first, second), piece, here + 1
                text.append(self.pieces[piece])
            if not step and (piece == self.nothing or here == MOST_PIECES_PER_FRAME):
                step = 1
            if step:
                t, here = t + step, 0
        return "".join(text).strip()


def open_session(path, threads):
    import onnxruntime
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = threads
    options.log_severity_level = 3
    return onnxruntime.InferenceSession(path, options, providers=["CPUExecutionProvider"])


def available():
    return all(os.path.isfile(p) for p in (ENCODER, DECODER, VOCABULARY))
