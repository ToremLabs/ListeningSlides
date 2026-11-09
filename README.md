# Listening Slides

Slides that follow your voice. You talk, and the slides move on when you have said what you wanted to say. No clicker.

Made by Adel Alouani. It's a working prototype, shared as is.

![Four slides of the example deck. On the third one, two of the three points are ticked.](docs/slides.png)

## Why this exists

I built the first version in one day at a hack session, mostly to see if it could actually work. A few people asked if they could try it, so here it is. Feel free to use it, break it and make it better.

## What it does

- It listens on your laptop and turns what you say into text.
- For each slide, you write a few points you want to make. The slides tick them off as you say them, in your own words, not only the exact ones. When everything is said, the deck moves on by itself.
- If you talk about an earlier slide, it can go back there, and then return to where you were.
- On the questions slide, a question from the room can bring up the slide that answers it.
- A remote on your phone shows your points ticking, your script, and next and back buttons.
- The arrow keys always work. The voice is a bonus, not a dependency.
- Optional: it can learn your voice and ignore other people.

<img src="docs/remote.png" width="300" alt="The phone remote on slide 4: two of the three points are said, the third is still open.">

## How it works

It's essentially three steps for every sentence you say.

1. **Listen.** The microphone is cut into sentences at each short pause. A speech-to-text model (faster-whisper) turns each one into text, on your laptop. The sound never leaves your computer.
2. **Understand.** The text goes to a language model, with what each slide is about, and your points and script for the slide on screen. The model answers a few small questions: which slide fits what was just said? Do you want to move? Which of your points have you said?
3. **Decide.** The deck moves only when the answers are clear enough:
   - all the points of the slide are said and you pause for about a second: next slide;
   - you clearly talk about an earlier slide: it goes back there;
   - you already talk about the next slide: it catches up;
   - on a questions slide, a sentence that belongs to another slide: it jumps there.

The probabilities come from the model's own token likelihoods, not from the model saying "90% sure", because that number is more of a habit than a measure.

One rule makes the timing work: the last point of each slide is its closing line, and only the sentence you just said can tick it. Without that rule, in a dry run of a real 13-slide talk, 7 slides moved on too early, because an earlier sentence sometimes meant the same thing as the closing line. With it, none did.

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

Copy `.env.example` to `.env` and put your key in it. By default it uses an OpenAI chat model (gpt-4.1-mini). Any endpoint that speaks the OpenAI chat format works, including a local server: change `url` and `model` in `config.json`.

Then start it:

```
python server.py
```

Open http://127.0.0.1:8090 in your browser, press F for full screen and V to start listening. Press N to open the remote on the laptop.

The first start downloads the speech-to-text model, which can take a few minutes. With an NVIDIA graphics card, also install `nvidia-cublas-cu12` and `nvidia-cudnn-cu12` and it runs on the card. Without one, it uses a smaller model on the processor, which is a bit slower but works.

## The phone remote

Open the remote on the laptop (N), then its settings (the gear): there is a QR code for your phone. The phone needs to be on the same Wi-Fi as the laptop. The link carries a key, so nobody else on the network can move your slides.

Many cafes and event networks keep devices apart, so the phone simply can't reach the laptop. Tailscale solves that: if the laptop has it, the QR code uses the Tailscale address. With `tailscale serve --bg --https=8443 http://127.0.0.1:8090`, it uses a private https address instead, and the remote installs on the phone like an app.

## Make your own deck

- `slides.html`: each `<section class="slide">` is one slide. Its `data-topic` says in one sentence what the slide is about. The model reads it, so write it the way you would explain the slide to someone.
- `points.json`: for each slide, a short list of the points you want to make. The last one is the closing line of the slide.
- `script.json`: optional, what you would ideally say on each slide. It helps the model, and you can read it on the remote. You don't have to follow it word for word.
- `data-auto="no"` marks a conversation slide, like questions or a demo with the room. It never moves on by itself, and it can jump anywhere when a sentence belongs to another slide.
- A last slide with `data-secret` is only reachable by asking for it.
- Put your pictures in `media/` and use them as `<img src="/media/photo.jpg">`.

You can also edit the points and the script from the remote while you rehearse.

**Try it without talking.** Start the server with `python server.py --no-mic`, then run `python dry_run.py` in a second window. It sends your script to the deck sentence by sentence and shows which points ticked, and after which sentence each slide would move on. If a slide moves on too early, make its last point closer to your real closing line.

## Settings

Everything is in `config.json`.

| Setting | What it does |
|---|---|
| `port` | The port of the slides. Default 8090. |
| `decider.use` | `auto`, `chat` or `decisions` (see below). |
| `decider.chat` | Any OpenAI-format chat endpoint: `url`, `model`, and `key_env`, the name of the key in `.env`. |
| `decider.decisions` | A typed decision endpoint, with a spending cap per run (`budget_usd`). |
| `speech` | The speech-to-text model for the graphics card and for the processor, and the language. |
| `vocabulary` | Names and words to spell right, like your name or a product name. |
| `last_point_closes` | The closing-line rule above. On by default. |
| `sure`, `fair` | How sure the model must be before a jump. You can also change them on the remote. |

**Which model.** I tested two on the example deck. Both ticked every point and moved on at the right sentence on all four talk slides. On 14 tricky sentences (questions from the room, "let me go back", random noise, passing mentions of an earlier slide), the typed decision model on OpenRouter (typesafe/jev-1.14) got 13 right and gpt-4.1-mini got 11. The chat model sometimes goes back to an earlier slide when you only mention it in passing. `auto` uses the decision model when its key is in `.env`, and the chat model otherwise, or when the first one fails.

## Only my voice (optional)

```
python fetch_voice_model.py
```

This downloads a speaker model of about 26 MB (WeSpeaker ResNet34 trained on VoxCeleb, converted by the sherpa-onnx project, CC BY 4.0). Restart the server, then in the remote's settings tap **Learn my voice** and talk normally for 30 seconds. **Learn the room** listens to other people for 15 seconds, which helps tell the voices apart. Then turn on **Only my voice**.

It's honestly not perfect: in a real room, other voices can score close to yours, so try it in the room before you rely on it.

## Privacy and safety

- The sound stays on your computer.
- The server listens on your network so your phone can reach it. Other devices can only open the remote, and only with the key in the QR code. Web pages from other sites can't send it commands.
- The text of each sentence goes to the model you choose, with your slide topics, points and script.
- `logs/` keeps one line for each sentence heard and each decision, on your computer only, so you can see what happened after a rehearsal. Delete it whenever you like.
- Your key, the logs and your voiceprint are listed in `.gitignore`, so they don't end up in a repository by accident.

## Known limits

- Tested on Windows 11 only. Mac and Linux should work, but I haven't tried them.
- Tested in English. Other languages need a multilingual speech model (`small` instead of `small.en`) and the right `language` code.
- A noisy room or a far microphone makes everything worse. A headset or a clip-on microphone helps a lot.
- Each decision takes about one second, so the slide moves a moment after you finish your sentence.
- It's a prototype, so expect a few rough edges.

## Related work

The idea itself is not new, and a few projects got there first:

- [StageMate](https://github.com/Langhalsdino/StageMate) (2017) is the closest one. It ticks off each point in a presenter view, and the last point can move to the next slide. It listens for a list of keywords for each point, where this one looks for the meaning.
- [VocalSlide](https://github.com/Keboo/VocalSlide) moves PowerPoint slides with speech to text and a small language model, both on the laptop. It goes to whichever slide you talk about, forward or back, but it doesn't follow your points.
- [moves](https://github.com/mdonmez/moves-cli) matches what you say to parts of a written script. Its author stopped it for two reasons: the delay, and the fact that speakers react to a slide only after it changes. The closing-line rule is meant to help with the second one, because the slide changes in the pause you make anyway after your closing line. The delay is still there.
- [Say It All](https://arxiv.org/abs/2103.14491) (2021) is a research project that highlights the parts of a slide you have already described. It doesn't move the slides.

So what this one adds is mostly the combination: points in your own words, a slide that knows when it's done, going back and returning, questions from the room, the voice check and the phone remote.

## Credits

faster-whisper (MIT) for speech to text, sounddevice for the microphone, sherpa-onnx (Apache 2.0) and a WeSpeaker model (CC BY 4.0) for the optional voice check, and qrcode for the phone link.

<!-- repo-only -->
## Contact

I'm Adel, and I run [Torem Labs](https://toremlabs.com) in Kyoto. I design and manufacture parts and prototypes, and I help people go from an idea to something real. If you try this, or if you'd like some help with your own project, I'd be really happy to hear from you: adel.alouani@toremlabs.com

<!-- /repo-only -->
## License

MIT, see [LICENSE](LICENSE).
