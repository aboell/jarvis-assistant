# A custom wake word

Jarvis wakes on **"Hey Jarvis"**. The wake-word engine, [openWakeWord](https://github.com/dscripka/openWakeWord),
ships three ready-made wake words: `hey_jarvis`, `alexa` and `hey_mycroft`. Renaming the assistant
(`[assistant] name`, or SETUP) changes what it calls itself, what the HUD shows and what it says, **but not
the wake word**: if you name it Friday, you still say "Hey Jarvis" until you add a model for "Hey Friday".

A custom wake word is a small model (a few hundred KB) trained from computer-generated speech of your
phrase. You don't record anything yourself. Expect about an hour, mostly waiting.

## Choosing a phrase

- Two or three words, three or more syllables: "Hey Friday", "Okay Nova", "Computer, listen". One short
  word ("Max") triggers falsely and misses often.
- Avoid phrases that come up in conversation or on TV, and words that sound like common ones.
- Spell it the way it sounds if the spelling is unusual ("hey sheevawn" rather than "hey Siobhan"): the
  training speech is generated from the text.

## Option 1: train it in a browser (easiest)

openWakeWord's README, under **Training New Models**, links a Google Colab notebook that does everything:
it generates thousands of spoken samples of your phrase, mixes in background noise and room echo, trains
the model and gives you the files to download.

1. Open the notebook from the README and sign in with a Google account. The free tier is enough; choose a
   GPU runtime if it offers one (Runtime > Change runtime type).
2. Set the target phrase, e.g. `hey friday`, and a model name, e.g. `hey_friday`.
3. Run all the cells (Runtime > Run all) and wait. With a GPU it takes roughly 30 to 60 minutes.
4. Download `hey_friday.onnx` (you can ignore the `.tflite` file).

## Option 2: train it on your own PC

The trainer is part of openWakeWord (`openwakeword/train.py`, already installed with Jarvis), but the
speech generator it uses (piper-sample-generator) runs on Linux, so on Windows use **WSL2** (Ubuntu). An
NVIDIA graphics card makes it much faster; without one, expect several hours.

1. In Ubuntu (WSL2), create a Python environment and install the training requirements:
   ```bash
   git clone https://github.com/dscripka/openWakeWord
   git clone https://github.com/rhasspy/piper-sample-generator
   python3 -m venv oww && source oww/bin/activate
   pip install -e ./openWakeWord[full] -r piper-sample-generator/requirements.txt
   ```
   Then download piper-sample-generator's voice model as its README describes.
2. Download the training data the Colab notebook uses (its download cells list the files and where they
   come from): precomputed negative features, a false-positive validation set, background noise clips and
   room impulse responses. Put them in folders such as `data/negative`, `data/background` and `data/rir`.
3. Write `hey_friday.yaml`:
   ```yaml
   model_name: hey_friday
   target_phrase: ["hey friday"]
   custom_negative_phrases: ["hey freddie", "friday"]   # near-misses it should ignore
   n_samples: 50000                # spoken samples to generate for training
   n_samples_val: 2000
   tts_batch_size: 50
   augmentation_batch_size: 16
   augmentation_rounds: 1
   piper_sample_generator_path: ./piper-sample-generator
   output_dir: ./my_models
   rir_paths: [./data/rir]
   background_paths: [./data/background]
   background_paths_duplication_rate: [1]
   false_positive_validation_data_path: ./data/validation_set_features.npy
   feature_data_files: {"ACAV100M_sample": "./data/negative/openwakeword_features_ACAV100M_2000_hrs_16bit.npy"}
   batch_n_per_class: {"ACAV100M_sample": 1024, "adversarial_negative": 50, "positive": 50}
   model_type: dnn
   layer_size: 32
   steps: 50000
   max_negative_weight: 1500
   target_false_positives_per_hour: 0.2
   total_length: 32000
   ```
   Use the data file names you actually downloaded. The notebook's own settings are a good starting point.
4. Run the three stages:
   ```bash
   python openWakeWord/openwakeword/train.py --training_config hey_friday.yaml --generate_clips
   python openWakeWord/openwakeword/train.py --training_config hey_friday.yaml --augment_clips
   python openWakeWord/openwakeword/train.py --training_config hey_friday.yaml --train_model
   ```
   The model is written to `my_models/hey_friday.onnx`.

## Using it in Jarvis

1. Copy `hey_friday.onnx` into the Jarvis folder, e.g. `models\wakeword\hey_friday.onnx`.
2. In SETTINGS > voice set `wake_word` to `models/wakeword/hey_friday.onnx` (a path relative to the Jarvis
   folder, or a full path). The HUD then shows "Hey Friday" as the wake phrase, worked out from the file
   name; set `wake_phrase` if you want it written differently.
3. SAVE, then RESTART. Say the phrase a few times from where you usually sit.

## Tuning

- **It wakes when nobody said it:** raise `wake_threshold` (e.g. 0.5 to 0.6). If that's not enough, train
  again with more `custom_negative_phrases` (the words it confused) or a lower
  `target_false_positives_per_hour`.
- **It misses you:** lower `wake_threshold` (e.g. 0.5 to 0.4), check the microphone level in the HUD, or
  train again with more `n_samples` and more `steps`.
- **It stops answering while it talks:** `barge_threshold` is the separate, slightly stricter threshold
  used while it's speaking (so its own voice doesn't wake it).

To go back to the built-in wake word, set `wake_word = "hey_jarvis"`.
