# Tracer

Tracer checks a draft report about a Korean company against its DART filings, and shows the wrong numbers together with the passages that prove them wrong. (DART is Korea's official disclosure system.) Code, not the LLM, compares and calculates the numbers. When the filings cannot settle a claim, Tracer says so.

[한국어](README.md)

https://github.com/user-attachments/assets/7326e432-a495-4ff9-bd76-ee7c83dbe8ca

<a href="docs/images/review.png"><img src="docs/images/review.png" width="49%" alt="A draft's 16.3% operating margin is marked as wrong, with 14.29% calculated from the filing and the source cells highlighted in the income statement"></a>
<a href="docs/images/chat.png"><img src="docs/images/chat.png" width="49%" alt="Chat that lists operating margin by year in a table and answers a question about raw materials with the filing open beside it"></a>

<sub>Left: checking a draft. Right: asking the filings a question. The draft in the video and pictures was written for this demo. The interface and video captions are in Korean.</sub>

## Why it exists

Checking one number in a report means finding the right table in the filings, then matching the period, the unit and whether the figure is consolidated or separate. That takes a long time. Hand the whole job to an AI and it will state a wrong number just as confidently. During development, the model used here once wrote ₩163.0 billion as ₩16.3 billion.

So Tracer splits the work. The AI reads what a sentence means and judges whether the filings agree. Code takes the numbers from the filings and does the math. The evidence opens at its place in the filing, so a person can check it right away. A local model is the default, so drafts can be checked before they are public.

## Features

- **Check a draft.** Paste text or upload a PDF, Word or Hangul file. Tracer finds the company, downloads its last three years of filings, and checks each sentence and table. For a wrong number it shows the correct value, the formula and the likely cause.
- **Ask the filings.** Ask things like "Show sales and operating margin for the last three years" or "What are the main raw materials?" in Korean. Tracer answers from the filings and opens the source. Answers it is unsure about are marked.
- **Return to past work.** Questions and check results are saved on your PC only. Reopen a past chat and keep asking, or reopen a checked draft and keep editing. You can turn saving off or delete the history.

## Architecture

Everything runs on one PC, and with the local model a draft never leaves it. If you choose the OpenAI model, the draft's sentences and parts of the related filings are sent to OpenAI.

![Current structure: Tracer finds the company in a draft, downloads its DART filings, searches for evidence, compares the numbers, and shows a verdict and the source for each sentence](docs/images/architecture-now.en.svg)

A plan for sharing it with more people is in the [deployment plan](docs/deploy.md) (Korean). It has not been built yet.

## Evaluation

| Item | Result |
| --- | ---: |
| Draft check: 129 sentences on 10 new companies | 91% |
| Draft check: a fixed set of 202 sentences | 95% |
| Questions: 108 answered in words | 90–92% |
| Questions: saying "I don't know" to 16 the filings cannot answer | 94% |
| Time to check a 20-sentence draft | 63.7 s → 52.4 s |

- An AI (Claude) wrote the questions and answers from the filings. No person reviewed them one by one.
- The sentences on 10 new companies were scored for the first time after the improvements were finished. The other sets include some items that were looked at during development.
- All results are for the local model. OpenAI gpt-6-luna scored 93% on the same 202 sentences. The OpenAI score and the question scores come from a version before the latest improvements.
- Sentences now appear as soon as they are checked, which cut the wait for the first result from 63.7 s to 0.2 s. Drafts of 10 sentences or fewer usually take 10–45 s, and take longer when a sentence needs a long review.

Times are medians on a PC with an RTX 5080 16 GB. Full results are in the [evaluation log](eval/results/README.md) and the [speed log](docs/speed.md) (both Korean).

## Tech stack

- **Server and storage**: Python 3.12, FastAPI, SQLite
- **Models**: Qwen3.5-9B on vLLM, OpenAI gpt-6-luna (optional)
- **Search**: BM25, the Kiwi Korean morphological analyzer, bge-reranker-v2-m3
- **Document reading**: pdfplumber, RapidOCR

## Running it

These steps use PowerShell on Windows 11. You need two things first.

- An [OpenDART](https://opendart.fss.or.kr) API key (free)
- An [OpenAI API key](https://platform.openai.com/api-keys), or an NVIDIA graphics card with at least 16 GB of memory

**1. Install Git and uv**

Skip this if you have them. Open a new PowerShell window afterwards. uv takes care of Python.

```powershell
winget install --id Git.Git -e
winget install --id astral-sh.uv -e
```

**2. Download**

```powershell
git clone https://github.com/troymerai/tracer.git
cd tracer
cp .env.example .env
notepad .env
```

**3. Configure**

Fill in these lines in the `.env` file that opens in Notepad, then save it.

```ini
DART_API_KEY=your_OpenDART_key
LLM_MODEL=gpt-6-luna
OPENAI_API_KEY=your_OpenAI_key
```

To use the local model on your graphics card instead, change only `DART_API_KEY` and follow the [local model guide](docs/local-model.md) (Korean) first.

**4. Run**

```powershell
uv run tracer app
```

The first run downloads the required packages (about 700 MB installed) and then opens `http://localhost:8600` in your browser. Paste a draft or search for a company, and Tracer downloads the filings. Press `Ctrl+C` in PowerShell to stop.

Run the tests with `uv run python -m pytest`.

## Limits

- Financial companies, companies that do not report in Korean won, and companies that recently changed their fiscal year end are not supported.
- Tracer is for one person on their own PC. Other devices cannot connect to it.
- It sometimes misses or misreads the table it needs, and in some cases the verdict is right but the explanation points to a different item.
