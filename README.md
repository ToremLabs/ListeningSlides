# Listening Slides

Listening Slides is a slide deck that follows your voice. When you have covered the points of a slide, Listening Slides shows the next slide. You present without a clicker, in your own words.

Adel Alouani made Listening Slides as a working prototype. We share it as it is.

<!-- repo-only -->
Listening Slides is a product of [Torem Labs Inc.](https://toremlabs.com) Its website is [slides.toremlabs.com](https://slides.toremlabs.com). There, you find the [features](https://slides.toremlabs.com/features.html) and a [guide to get started](https://slides.toremlabs.com/get-started.html).

<!-- /repo-only -->

![Slides 1, 3, 4 and 6 of the example deck. On slide 4, two of the three points have a tick.](docs/slides.png)

## Why we share it

We made the first version in one day at a hack session, because we simply wanted to know if the idea works. Some people at the session asked to try it, so we share it here. You can use it and change it as you like.

## What it does

- The server listens to the microphone of your laptop, and it changes your speech into text on the laptop.
- For each slide, you write the points that you want to say. When you say a point in your own words, the deck marks it with a tick.
- When you have covered the points of a slide, the deck shows the next slide.
- If you talk about an earlier slide, the deck shows that slide. When you talk about your current slide again, the deck returns to it.
- On the questions slide, if you talk about one of your slides, the deck shows that slide.
- The remote on your phone shows your points, your script, and the buttons for the next and the previous slide.
- The arrow keys always work, so you can give your talk without the voice control.
- You can use your slides from PowerPoint, Google Slides, Keynote or Canva. On Windows, you can also present in PowerPoint itself.
- If you want, the server can learn your voice and ignore other voices.

<img src="docs/remote.png" width="300" alt="The phone remote on slide 4. Two of the three points have a tick. The third point does not have a tick yet.">

## How it works

For each sentence that you say, the server does three steps.

1. **Listen.** At each short pause, the server divides the sound from the microphone into sentences. A speech-to-text model (faster-whisper) changes each sentence into text on your laptop. The sound stays on your laptop.
2. **Understand.** The server sends the text to a language model. It also sends the topic of each slide, and the points and the script of the current slide. The language model answers three short questions: Which slide is the sentence about? Do you want to change the slide? Which of your points did you say?
3. **Decide.** The deck changes the slide only when the answers are clear:
   - If you said all the points of the slide and you stop for approximately one second, the deck goes to the next slide.
   - If you clearly talk about an earlier slide, the deck returns to that slide.
   - If you already talk about the next slide, the deck goes to the next slide.
   - On a questions slide, if a sentence is about a different slide, the deck shows that slide.

The server reads how sure the language model is from the probabilities of the tokens in its answer. It does not ask the language model for a percentage, because that number is not a real measurement.

We added one rule for the timing. The last point of each slide is its closing line, and only your most recent sentence can mark this point. We tested a real 13-slide talk without this rule, with text and no voice. Seven slides changed too early, because an earlier sentence had the same meaning as the closing line. With the rule, no slide changed too early.

Speakers also skip a point sometimes, or they say it in very different words. So if you said the closing line and only one other point is missing, the deck also goes to the next slide. This applies only to a slide with three points or more.

## The first real talk

On 28 November 2026, Adel Alouani gave a 34-minute talk at a meetup with Listening Slides. That talk also used some parts that we do not share here, for example a 3D printer.

- The voice of the presenter changed 9 of the 12 slides, and the presenter changed the other 3 by hand.
- The typed decision model answered 392 times with no error, and the median time for one decision was 0.34 seconds.
- The speech-to-text model needed a median time of 0.18 seconds for each sentence.

We learned two things that day, and we changed the code after the talk.

- **Bluetooth.** Before the talk, the Bluetooth headset disconnected, and the server waited for it. Later, the headset sent no sound, but Windows still showed it. Voice control stopped for approximately 75 minutes in total, and the talk continued with the laptop microphone. The long wait was a mistake in our code. Now the server does not wait for a lost microphone. If the microphone sends no sound for 15 seconds, the server changes to the default microphone of the laptop.
- **Questions from the room.** The laptop microphone heard only the presenter, and it did not hear the questions from the room. On the questions slide, the deck followed the answers of the presenter. If you want the deck to follow the questions, repeat each question into your microphone.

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

Copy `.env.example` to `.env`, and write your key in `.env`. By default, the server uses an OpenAI chat model (gpt-6-sol). With this model, a 30-minute talk costs less than 1 US dollar. You can use any endpoint that uses the OpenAI chat format, for example a model on your own computer. To use a different endpoint, change `url` and `model` in `config.json`.

Start the server:

```
python server.py
```

Open http://127.0.0.1:8090 in your browser to see the deck. Press F for full screen. Press V to start the microphone. Press N to open the remote on the laptop.

At the first start, the server downloads the speech-to-text model. This can take a few minutes. Later starts use the copy on your laptop and are much faster. If you have an NVIDIA graphics card, also install `nvidia-cublas-cu12` and `nvidia-cudnn-cu12`. Then the speech-to-text model runs on the graphics card. Without one, the server uses a smaller model on the processor. It is slower, but it works.

## The phone remote

Open the remote on the laptop (N). Open its settings (the gear icon), and scan the QR code with your phone. The phone must be on the same Wi-Fi as the laptop. The link contains a key, so other people on the network cannot change your slides.

Many cafe and event networks isolate each device, and then the phone cannot connect to the laptop. We use Tailscale for this problem. If Tailscale is on the laptop, the QR code contains the Tailscale address. If you also run `tailscale serve --bg --https=8443 http://127.0.0.1:8090`, the QR code contains a private https address. Then you can install the remote on the phone as an app.

## Microphones

In the settings of the remote, select your microphone. "Laptop default" is the microphone that your laptop uses.

- On Windows, if you connect a headset while the server runs, the server finds it in a few seconds. On Mac and Linux, tap **Look for microphones again**.
- If your microphone sends no sound for 15 seconds, the server changes to the default microphone, and the remote shows the reason. On Windows, if you connect your microphone again, the server uses it again.
- A wired microphone is safer than a Bluetooth headset, because a Bluetooth headset can stop without a warning.

## Use your slides from PowerPoint, Google Slides, Keynote or Canva

Save your slides as a PDF. If you can, also save them as a PowerPoint file (.pptx), because the .pptx contains your speaker notes. Then make a deck from them:

```
python import_deck.py my-talk.pdf my-talk.pptx
python server.py --deck decks/my-talk
```

| Tool | Save the PDF | Save the .pptx |
|---|---|---|
| PowerPoint | File > Save a Copy > PDF | Use your file |
| Google Slides | File > Download > PDF document | File > Download > Microsoft PowerPoint |
| Keynote | File > Export To > PDF | File > Export To > PowerPoint |
| Canva | Share > Download > PDF Standard | Share > Download > PowerPoint |

On Windows with PowerPoint, the .pptx alone is enough, because PowerPoint makes the PDF.

The import makes the folder `decks/my-talk`:

- Each slide becomes a picture. The deck shows the pictures, so animations and videos do not play.
- The language model writes one topic for each slide, from the slide text and your speaker notes.
- If the speaker notes of a slide contain a list, the list becomes the points of the slide. If not, the language model writes 2 to 4 points. Read the points in `points.json` or on the remote, and write them in your own words.
- The rest of your speaker notes becomes the script, and the remote shows it.
- A slide with "Questions" or "Thank you" becomes a conversation slide (see below).
- The deck does not contain the hidden slides of the .pptx.
- If you import again, the import keeps your `points.json`. To get new points, delete the file.

The import sends the text of your slides and notes to the language model one time. If you add `--offline`, the import sends nothing. Then the topics come only from the slide text, and the points come only from the lists in your notes.

We tested the import with PDF and .pptx files from PowerPoint, Google Slides and Canva. We did not test files from Keynote, because we did not have a Mac for the test.

## Present in PowerPoint (Windows)

If you want to present in PowerPoint itself, with its animations, videos and presenter view, use the PowerPoint link:

```
python import_deck.py my-talk.pptx
python server.py --deck decks/my-talk --powerpoint
```

Then open `my-talk.pptx` in PowerPoint, and start the slide show.

- The server opens the deck page in a small window. Keep this window open, because it listens and decides. PowerPoint shows the slides.
- When the slide show starts, the voice control starts. When the slide show ends, the voice control stops.
- When the deck changes the slide, PowerPoint shows the same slide.
- When you press a key or a clicker in PowerPoint, the deck shows the slide of PowerPoint.
- PowerPoint does not have to be the window in front.
- Close all other browser tabs of the deck before your talk. If two deck pages are open, the deck follows the page that changed last, and PowerPoint follows the deck.

The link goes directly to a slide. Click animations on that slide wait for your clicker, as usual. The link works only on Windows, because it uses the automation interface of PowerPoint (COM).

Google Slides, Keynote and Canva do not have an interface that another program can use to change the slide of a running show. A program can only send key presses to their window. If a different window is in front, the key presses go to that window, for example into a chat. Thus, for these tools, use the import.

## Make your own deck in HTML

- `slides.html`: each `<section class="slide">` is one slide. Its `data-topic` says in one sentence what the slide is about. The language model reads this sentence, so write it as you would explain the slide to a person.
- `points.json`: for each slide, a short list of the points that you want to say. The last point is the closing line of the slide.
- `script.json`: optional. It contains the text that you want to say on each slide. It helps the language model, and you can read it on the remote. You do not have to say it word for word.
- `data-auto="no"` marks a conversation slide, for example questions or a demo with the room. From a conversation slide, the deck does not go to the next slide by itself. If a sentence is about a different slide, the deck shows that slide.
- If the last slide has `data-secret`, the deck shows it only when you ask for it.
- Put your pictures in `media/`, and use them with `<img src="/media/photo.jpg">`.

You can also edit the points and the script on the remote when you rehearse.

**Test your deck without your voice.** Start the server with `python server.py --no-mic`. Then run `python dry_run.py` in a second window. It sends the text of `script.json` to the server, one sentence at a time. It shows which points got a tick, and the sentence where each slide changes. If a slide changes too early, write its last point closer to your real closing line. If the language model does not answer in time, the script shows the number of late answers.

**Test your deck with sound.** Record your talk as a WAV file (16 kHz, mono, 16-bit). Start the server with `python server.py --wav talk.wav`, open the deck, and press V. The server then uses the file in place of the microphone, in real time.

## Make a deck with an AI assistant

If you do not write HTML, an AI assistant can write the deck for you. The assistant needs three things: the two example files, the prompt below, and your talk.

1. Make a folder for your deck, for example `decks/my-talk`.
2. Start a chat with your AI assistant. Attach `slides.html` and `points.json` from this repo.
3. Paste the prompt below into the chat. Under the prompt, paste your talk: an outline, your notes or your full script.
4. Save the three files from the assistant in `decks/my-talk`.
5. Put your pictures in `decks/my-talk/media/`.
6. Start the server with `python server.py --deck decks/my-talk`, and open the deck.

Then test the deck without your voice. Start the server with `python server.py --deck decks/my-talk --no-mic`. In a second window, run `python dry_run.py --deck decks/my-talk`. If a slide changes too early, ask the assistant to change the last point of that slide.

```text
I give a talk, and I want a deck for Listening Slides. Listening Slides is a slide deck
that follows the voice of the presenter. I attach two example files: slides.html and
points.json. My talk is under this prompt.

Make three files for my talk.

1. slides.html
   - Keep the header, the footer, the element with id "hud" and the script line of the
     example. Do not change them.
   - Make one <section class="slide"> for each slide, in the order of my talk. The first
     section also has the class "on".
   - Give each section a data-topic attribute. In one or two sentences, it says what the
     slide is about, as I would explain it to a person.
   - If a slide is for a conversation with the room, such as questions or a demo, add
     data-auto="no" to its section.
   - Keep the text on each slide short: a headline, and at most a few words or one picture.
   - For a picture, use <img src="/media/NAME.jpg">. Tell me the name of each file that I
     must add.
   - You can change the colors in the <style> part to match my talk.

2. points.json
   - A list with one entry for each section, in the same order.
   - Each entry is a list of one to four short points that I say on that slide.
   - Take each point from the script of that slide. Do not write a point that I do not
     say, such as a title or a question to the room.
   - The last point is the closing line of the slide: the last sentence of the script of
     that slide.

3. script.json
   - A list with one entry for each section, in the same order.
   - Each entry is a list with one paragraph: what I say on that slide, in my own words.

Write the points and the script in the language of my talk. Do not add slides or points
that are not in my talk.
```

Read the points before you present. The deck changes the slide when you have said all its points. Make sure that you really say each point.

## Settings

All the settings are in `config.json`.

| Setting | What it does |
|---|---|
| `port` | The port of the server. The default is 8090. |
| `decider.use` | `auto`, `chat` or `decisions`. See "Which language model" below. |
| `decider.chat` | The chat model: an endpoint in the OpenAI chat format, with `url`, `model` and `key_env` (the name of the key in `.env`). `extra` adds settings to each request: `reasoning_effort: none` makes the model answer at once. If your endpoint does not know this setting, remove it. |
| `decider.decisions` | The typed decision model, with a maximum cost for each run (`budget_usd`). `provider` holds the routing rules of OpenRouter. With the default `{"zdr": true}`, OpenRouter sends each request only to a route that keeps no data. If no such route is available, the request fails, and the server uses the chat model. |
| `timeout_s` | In `decider.chat` and `decider.decisions`: the longest time that the server waits for that model. |
| `decider.hedge_s` | If the typed decision model does not answer in this time, the server also asks the chat model. The server uses the first good answer. |
| `decider.budget_s` | The longest time for one decision. The default is 3 seconds. After this time, the sentence gets no decision. If your model is slow, make this time longer. |
| `decider.rest_s` | If a model fails, the server does not use it for this time, except for a short test call. |
| `speech` | The speech-to-text model for the graphics card and for the processor, and the language. |
| `vocabulary` | Names and words that the speech-to-text model must spell correctly, for example your name or a product name. |
| `last_point_closes` | The rule for the closing line, from "How it works". It is on by default. |
| `allow_one_missing` | The rule for one missing point, from "How it works". It is on by default. |
| `sure`, `fair` | How sure the language model must be before the deck changes the slide. You can also change these values on the remote. |

**Which language model.** On 29 November 2026, we changed the default chat model from gpt-4.1-mini to gpt-6-sol, because OpenAI stops gpt-4.1-mini on 14 January 2027. We tested three chat models on the example deck. With each model, the deck marked all the points and changed each of the four talk slides at the correct sentence. Then we tested 12 difficult sentences: questions from the room, "show me the first slide again", random noise, and short mentions of an earlier slide. We ran these tests through OpenRouter, which sends the requests to OpenAI.

In this test, gpt-6-sol was correct 12 times, gpt-4.1-mini was correct 10 times, and gpt-6-luna was correct 8 times. OpenAI recommends gpt-6-luna as the replacement, and it costs 20 times less than gpt-6-sol. But in our test, gpt-6-luna stayed on the current slide for three questions from the room. In all our tests, gpt-6-sol did not answer in time for 2 of approximately 80 sentences. For those 2 sentences, the deck did nothing. To use gpt-6-luna, change `model` in `config.json`.

On a different set of 14 difficult sentences, the typed decision model on OpenRouter (typesafe/jev-1.14) was correct 13 times. With `auto`, the server uses the typed decision model if its key is in `.env`. If that key is not there, or if the typed decision model fails, the server uses the chat model.

## Only my voice (optional)

```
python fetch_voice_model.py
```

This command downloads a voice model of approximately 26 MB. It is WeSpeaker ResNet34, trained on VoxCeleb and converted by the sherpa-onnx project (CC BY 4.0).

1. Restart the server.
2. In the settings of the remote, tap **Learn my voice**, and talk normally for 30 seconds.
3. Tap **Learn the room**. The server listens to other people for 15 seconds, so that it can identify the different voices.
4. Select **Only my voice**.

The voice check is not perfect. In a real room, the score of another voice can be near your score. Test it in the room before your talk.

## Privacy and safety

- The sound stays on your laptop.
- The server is open on your network, so that your phone can connect to it. Other devices can open only the remote, and only with the key in the QR code. Web pages from other sites cannot send commands to the server.
- The server sends the text of each sentence to the language model that you choose. It also sends your slide topics, your points and your script.
- The server writes one line for each sentence and each decision in `logs/`, only on your laptop. After a rehearsal, you can read what happened. You can delete this folder at any time.
- `.gitignore` lists `.env`, the logs and your voiceprint, so git does not add them to a repository by accident.

## Known limits

- We tested it only on Windows 11. It should work on Mac and Linux, but we did not test it there.
- We tested it only in English. For a different language, use a multilingual speech-to-text model (`small`, not `small.en`) and the correct `language` code.
- A noisy room or a microphone far from you makes the results worse. A wired clip-on microphone gives the best results.
- Only on Windows, the server finds a new microphone by itself.
- The PowerPoint link works only on Windows. A deck from the import shows pictures, so animations and videos do not play.
- Each decision takes 0.3 to 1 second, so the slide changes a short time after the end of your sentence.
- It is a prototype, so some parts are not finished.

## Related work

The idea is not new. Other projects did parts of it before this one:

- [StageMate](https://github.com/Langhalsdino/StageMate) (2017) is the most similar project. It marks each point in a presenter view, and the last point can change the slide. StageMate looks for a list of keywords for each point. Listening Slides looks for the meaning of the sentence.
- [VocalSlide](https://github.com/Keboo/VocalSlide) changes PowerPoint slides with speech to text and a small language model, both on the laptop. It goes to the slide that you talk about, forward or backward. It does not follow your points.
- [moves](https://github.com/mdonmez/moves-cli) compares what you say with parts of a written script. Its author stopped the project for two reasons. The first reason is the delay. The second reason is that speakers react to a slide only after it changes. We made the closing-line rule for the second problem, so the slide changes in the pause after your closing line. The delay is still there.
- [Say It All](https://arxiv.org/abs/2103.14491) (2021) is a research project. It highlights the parts of a slide that you already described. It does not change the slides.

As far as we know, no other project has all of these together:

- points in your own words,
- the closing-line rule,
- a return to earlier slides,
- a questions slide,
- the voice check,
- the phone remote.

## Credits

Listening Slides uses:

- faster-whisper (MIT) for speech to text,
- sounddevice for the microphone,
- sherpa-onnx (Apache 2.0) and a WeSpeaker model (CC BY 4.0) for the optional voice check,
- qrcode for the QR code of the phone link.

<!-- repo-only -->
## Contact

[Torem Labs Inc.](https://toremlabs.com) is a company in Kyoto. We design and manufacture parts and prototypes, and we help people make real objects from their ideas. If you try Listening Slides, we would love to hear how it went. You can also write to us if you want help with your own project: hello@toremlabs.com

## Contributions

Torem Labs Inc. keeps this repository. Only Torem Labs changes the main branch and makes the releases.

- To ask a question or share an idea, open a discussion in the Discussions tab.
- To suggest a change, open a pull request. Torem Labs reads the pull requests and decides which changes go in.
- To report a security problem, use "Report a vulnerability" in the Security tab. Do not write about the problem in a public discussion.

The MIT License covers the code. The license does not cover the name or the logo of Torem Labs.

<!-- /repo-only -->
## License

MIT. See [LICENSE](LICENSE).
