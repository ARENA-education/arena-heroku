# System Requirements

What each day needs: earlier days, GPU, runtime, which Colab runtime it needs, downloads, RAM, API keys and API spend. Click a row for the details, which also appear at the start of each day. Runtimes leave out downloads and API calls; GPU times measured on a 16 GB RTX A4000 (FP32 19.2 TFLOPs, BF16 77 TFLOPs).

**We recommend for most days renting something comparable to the A4000**.
Any modern-ish gaming GPU you have locally (3000/4000/5000 series) will probably also suffice, but you might find it tight on memory constrained days.
See [here](https://slop.sus.cat/infrastructure/gpu-availability/#) to get a glance at GPU rental availability (which has been getting tight as of Q4 2026).

**Colab Free (T4):** a T4 GPU with 15 GB of GPU memory (about 14.6 GiB usable from PyTorch), 12.7 GB of RAM and about 112 GB of disk. FP32 8.1 TFLOPs, FP16 65 TFLOPs (no hardware BF16).

**Colab Pro (L4):** an L4 GPU with 24 GB of GPU memory (22.5 GiB as Colab reports it), about 53 GB of RAM and about 235 GB of disk. FP32 30.3 TFLOPs, BF16 121 TFLOPs.

- **📚 Do first:** the earlier days that this one builds on. In brackets: days that help, but that you can skip. Click the row to see what for.
- **GPU:** peak VRAM; in brackets, with `LOW_GPU_MEM` (switches itself on for smaller cards). `*`: one section needs more than that; click the row to see which.
    - <span class="sysreq-swatch sysreq-l0">not needed</span> : The material doesn't use a GPU (e.g. an API heavy day), or the model is small enough that training it on CPU suffices.
    - <span class="sysreq-swatch sysreq-l1">optional</span> : The day runs faster on a GPU, but if you don't mind things running a bit slower or feedback loops being more sluggish, you can make do with CPU.
    - <span class="sysreq-swatch sysreq-l2">recommended</span> : *Technically* one could complete this day on CPU, but it would be frustrating, and you might be waiting hours for training runs to complete or skip some sections.
    - <span class="sysreq-swatch sysreq-l3">16 GiB card</span> : The day is de-facto impossible without a GPU, and VRAM requirements are non-trivial (expect to be loading and tinkering with LLMs).
    - <span class="sysreq-swatch sysreq-l4">bigger</span> : The day loads large VRAM hungry models for which a 16 GiB card won't be enough.
        - Every day has been adjusted to check for available VRAM, and then shrink things down (quantize the model, smaller batch size etc.)
          such that every day technically fits in <span class="sysreq-swatch sysreq-l3">16 GiB</span>, potentially at the cost of getting slightly different results.
- **Colab:**
    - <span class="sysreq-swatch sysreq-l0">CPU only</span> : The day doesn't need a GPU, so Colab's free CPU runtime suffices.
    - <span class="sysreq-swatch sysreq-l1">free</span> : The free GPU (T4) on colab suffices.
    - <span class="sysreq-swatch sysreq-l2">Pro recommended</span> : T4 is an underpowered card, and lacks bf16 support, so these days run slow or tight on memory, and we recommend Colab Pro (L4).
    - <span class="sysreq-swatch sysreq-l3">Pro</span> : The day is so slow on T4 to be unusable, or we blow out the RAM/VRAM/Disk limits on Colab Free. Use an L4 GPU (next cheapest).
    - <span class="sysreq-swatch sysreq-l4">Pro+</span> : Not even an L4 will do, will need an A100/G4 GPU (costly on compute credits!)
    - <span class="sysreq-swatch sysreq-lq">untested</span> : Not yet tested with colab.
- **Download:** <span class="sysreq-swatch sysreq-l0"><0.3</span> · <span class="sysreq-swatch sysreq-l1"><2</span> · <span class="sysreq-swatch sysreq-l2">2–20</span> · <span class="sysreq-swatch sysreq-l3">20–100</span> · <span class="sysreq-swatch sysreq-l4">>100 GiB</span>
- **💵 API:** what one run of the day's solutions costs in API calls (USD, via OpenRouter), as billed in our own runs; a range where runs differed, and `>` where we stopped a run at a spending cap. A `?` marks an estimate from reading the code. Click the row for a per-section breakdown. <span class="sysreq-swatch sysreq-">no API calls</span> · <span class="sysreq-swatch sysreq-l1">&lt;<span>&#36;</span>0.01</span> · <span class="sysreq-swatch sysreq-l2">&lt;<span>&#36;</span>0.10</span> · <span class="sysreq-swatch sysreq-l3">&lt;<span>&#36;</span>1</span> · <span class="sysreq-swatch sysreq-l4">&lt;<span>&#36;</span>10</span>. This is the cost of running the solutions once: while developing your own solutions you'll likely run things several times, so expect to spend more.
- **⏱️ API:** how long one run of the day's solutions spends waiting on API calls.
- **🔑 Keys:** "(optional)" means only some sections use the key.
    - **HF:** Hugging Face. A free account, needed to download gated models (e.g. Gemma, Llama).
    - **WandB:** Weights & Biases. A free account, for logging training runs.
    - **OpenRouter:** paid, for calling models through an API.
    - **NDIF:** free, for running models remotely.
    - **OpenAI:** paid, for calling OpenAI's models directly.
