# Listening Slides

These slides follow your voice. You talk, and when you have said all the points of a slide, the deck goes to the next slide. You do not need a clicker.

Made by Adel Alouani. This is a working prototype, and I share it as it is.

![Four slides of the example deck. On the third slide, two of the three points have a tick.](docs/slides.png)

## Why this exists

I built the first version in one day at a hack session. I wanted to know if the idea works. Some people asked to try it, so I share it here. You can use it, break it and make it better.

## What it does

- The deck listens to the microphone of your laptop. It changes your speech into text on the laptop.
- For each slide, you write the points that you want to say. When you say a point, the deck marks it as said. You can use your own words.
- When you have said all the points of a slide, the deck goes to the next slide.
- If you talk about an earlier slide, the deck shows that slide. When you talk about your current slide again, the deck returns to it.
- On the questions slide, if a person asks about one of your slides, the deck shows that slide.
- A remote on your phone shows your points, your script, and buttons for the next and the previous slide. Each point gets a tick when you say it.
- The arrow keys always work. You do not need the voice control to give your talk.
- Optional: the deck can learn your voice and ignore other voices.

<img src="docs/remote.png" width="300" alt="The phone remote on slide 4. Two of the three points have a tick. The third point does not have a tick yet.">

## How it works

For each sentence that you say, the deck does three steps.

1. **Listen.** At each short pause, the deck divides the sound from the microphone into sentences. A speech-to-text model (faster-whisper) changes each sentence into text on your laptop. The sound stays on your computer.
2. **Understand.** The deck sends the text to a language model. It also sends the topic of each slide, and the points and the script of the current slide. The model answers three short questions: Which slide is the sentence about? Do you want to change the slide? Which of your points did you say?
3. **Decide.** The deck changes the slide only when the answers are clear:
   - If you said all the points of the slide and you stop for approximately one second, the deck goes to the next slide.
   - If you clearly talk about an earlier slide, the deck returns to that slide.
   - If you already talk about the next slide, the deck goes to the next slide.
   - On a questions slide, if a sentence is about a different slide, the deck shows that slide.

The deck reads how sure the model is from the probabilities of the tokens in the model's answer. It does not ask the model for a percentage, because that number is not a real measurement.

One rule makes the timing correct. The last point of each slide is its closing line, and only your most recent sentence can mark this point as said. I tested a real 13-slide talk without this rule, with text and no voice. Seven slides changed too early, because an earlier sentence had the same meaning as the closing line. With the rule, no slide changed too early.

## Install

You need Python 3.10 or newer, a microphone, and a key for a language model.

<!-- repo-only -->
```
git clone https://github.com/ToremLabs/ListeningSlides.git
cd ListeningSlides
```

<!-- /repo-only -->
```
pip install -r requirements.txt
```

Copy `.env.example` to `.env`, and write your key in `.env`. By default, the deck uses an OpenAI chat model (gpt-4.1-mini). You can use any endpoint that uses the OpenAI chat format, for example a local server. To use a different endpoint, change `url` and `model` in `config.json`.

Start the server:

```
python server.py
```

Open http://127.0.0.1:8090 in your browser. Press F for full screen. Press V to start the microphone. Press N to open the remote on the laptop.

When you start the server for the first time, it downloads the speech-to-text model. This can take a few minutes. Later starts use the copy on your computer and are much faster. If you have an NVIDIA graphics card, also install `nvidia-cublas-cu12` and `nvidia-cudnn-cu12`. Then the model runs on the graphics card. If you do not have one, the server uses a smaller model on the processor. This is slower, but it works.

## The phone remote

Open the remote on the laptop (N). Open its settings (the gear icon), and scan the QR code with your phone. The phone must be on the same Wi-Fi as the laptop. The link contains a key, so other people on the network cannot change your slides.

Many cafe and event networks isolate each device. On these networks, the phone cannot connect to the laptop. Tailscale solves this problem. If Tailscale is on the laptop, the QR code uses the Tailscale address. If you also run `tailscale serve --bg --https=8443 http://127.0.0.1:8090`, the QR code uses a private https address. Then you can install the remote on the phone as an app.

## Make your own deck

- `slides.html`: each `<section class="slide">` is one slide. Its `data-topic` tells in one sentence what the slide is about. The model reads this sentence, so write it as you would explain the slide to a person.
- `points.json`: for each slide, a short list of the points that you want to say. The last point is the closing line of the slide.
- `script.json`: optional. It contains the text that you want to say on each slide. It helps the model, and you can read it on the remote. You do not have to say it word for word.
- `data-auto="no"` marks a conversation slide, for example questions or a demo with the room. The deck does not go to the next slide automatically from a conversation slide. If a sentence is about a different slide, the deck shows that slide.
- If the last slide has `data-secret`, the deck shows it only when you ask for it.
- Put your pictures in `media/`. Use them with `<img src="/media/photo.jpg">`.

You can also edit the points and the script on the remote when you rehearse.

**Test your deck without your voice.** Start the server with `python server.py --no-mic`. Then run `python dry_run.py` in a second window. `dry_run.py` sends the text of `script.json` to the deck, one sentence at a time. It shows which points got a tick, and the sentence where each slide changes. If a slide changes too early, write its last point closer to your real closing line.

## Settings

All the settings are in `config.json`.

| Setting | What it does |
|---|---|
| `port` | The port of the server. The default is 8090. |
| `decider.use` | `auto`, `chat` or `decisions`. See "Which model" below. |
| `decider.chat` | An OpenAI-format chat endpoint: `url`, `model`, and `key_env` (the name of the key in `.env`). |
| `decider.decisions` | A typed decision endpoint, with a maximum cost for each run (`budget_usd`). |
| `speech` | The speech-to-text model for the graphics card and for the processor, and the language. |
| `vocabulary` | Names and words that the speech-to-text model must spell correctly, for example your name or a product name. |
| `last_point_closes` | The closing-line rule from "How it works". It is on by default. |
| `sure`, `fair` | How sure the model must be before the deck changes the slide. You can also change these values on the remote. |

**Which model.** I tested two models on the example deck. On the four talk slides, both models marked all the points and changed the slide at the correct sentence. I also tested 14 difficult sentences: questions from the room, "let me go back", random noise, and short mentions of an earlier slide. The typed decision model on OpenRouter (typesafe/jev-1.14) was correct 13 times. gpt-4.1-mini was correct 11 times. The chat model sometimes returns to an earlier slide when you only mention that slide.

With `auto`, the server uses the decision model if its key is in `.env`. If that key is not there, or if the decision model fails, the server uses the chat model.

## Only my voice (optional)

```
python fetch_voice_model.py
```

This command downloads a speaker model of approximately 26 MB. It is WeSpeaker ResNet34, trained on VoxCeleb and converted by the sherpa-onnx project (CC BY 4.0).

1. Restart the server.
2. In the settings of the remote, tap **Learn my voice**, and talk normally for 30 seconds.
3. Tap **Learn the room**. The server listens to other people for 15 seconds, and this helps it to identify the different voices.
4. Select **Only my voice**.

This check is not perfect. In a real room, other voices can get a score near your score. Test it in the room before your talk.

## Privacy and safety

- The sound stays on your computer.
- The server is open on your network, so that your phone can connect to it. Other devices can open only the remote, and only with the key in the QR code. Web pages from other sites cannot send commands to the server.
- The deck sends the text of each sentence to the model that you choose. It also sends your slide topics, your points and your script.
- `logs/` keeps one line for each sentence and each decision, only on your computer. After a rehearsal, you can read what happened. You can delete this folder at any time.
- `.gitignore` contains your key, the logs and your voiceprint, so git does not add them to a repository by accident.

## Known limits

- I tested it only on Windows 11. It should work on Mac and Linux, but I did not test it there.
- I tested it only in English. For a different language, use a multilingual speech model (`small`, not `small.en`) and the correct `language` code.
- A noisy room or a microphone far from you makes the results worse. A headset or a clip-on microphone gives much better results.
- Each decision takes approximately one second. So the slide changes a short time after the end of your sentence.
- It is a prototype, so some parts are not finished.

## Related work

The idea is not new. Other projects did parts of it before this one:

- [StageMate](https://github.com/Langhalsdino/StageMate) (2017) is the most similar project. It marks each point in a presenter view, and the last point can change the slide. StageMate looks for a list of keywords for each point. This project looks for the meaning of the sentence.
- [VocalSlide](https://github.com/Keboo/VocalSlide) changes PowerPoint slides with speech to text and a small language model, both on the laptop. It goes to the slide that you talk about, forward or backward. It does not follow your points.
- [moves](https://github.com/mdonmez/moves-cli) compares what you say with parts of a written script. Its author stopped the project for two reasons. The first reason is the delay. The second reason is that speakers react to a slide only after it changes. I made the closing-line rule for the second problem: the slide changes in the pause after your closing line. The delay is still there.
- [Say It All](https://arxiv.org/abs/2103.14491) (2021) is a research project. It highlights the parts of a slide that you already described. It does not change the slides.

This project combines the functions below. I did not find a different project that has all of them:

- points in your own words,
- the closing-line rule,
- a return to earlier slides,
- questions from the room,
- the voice check,
- the phone remote.

## Credits

This project uses:

- faster-whisper (MIT) for speech to text,
- sounddevice for the microphone,
- sherpa-onnx (Apache 2.0) and a WeSpeaker model (CC BY 4.0) for the optional voice check,
- qrcode for the QR code of the phone link.

<!-- repo-only -->
## Contact

I am Adel, and I run [Torem Labs](https://toremlabs.com) in Kyoto. I design and manufacture parts and prototypes. I help people make real objects from their ideas. If you try this project, or if you want help with your own project, please send me an email: adel.alouani@toremlabs.com

<!-- /repo-only -->
## License

MIT. See [LICENSE](LICENSE).
