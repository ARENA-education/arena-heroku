# Setup Instructions

> Note - this material exists in the [ARENA repo](https://github.com/ARENA-education/ARENA_materials), on the `main` branch.

---

There are 3 main ways to access the course:

1. **Colab**. Each day of exercises has 2 Colab notebooks (linked at the top of the exercise page on this website). The "exercise Colab" leaves functions blank for you to fill in, and the "solution Colab" exists as a reference. This option doesn't rely on this website at all - the content is self-contained in the notebooks. The first cells download the day's exercise files and install any packages Colab is missing. Days that call an API read their keys (e.g. `OPENROUTER_API_KEY`, `HF_TOKEN`) from Colab's **Secrets** (the key icon in the left sidebar); the [system requirements](/system-requirements/) page lists which keys each day needs. *Recommended if you want to avoid environment setup.*

2. **VS Code (blank files)**. Clone the [ARENA repo](https://github.com/ARENA-education/ARENA_materials), run its install script (see [VS Code setup](#vs-code-setup) below), and create a blank Python file in the exercise directory (e.g. `chapter0_fundamentals/exercises/part1_ray_tracing/answers.py`). Read through exercises on this website, copying code blocks and filling in solutions, starting with the day's **Setup code** (`import arena_lib` / `arena_lib.setup("0.1")`, then the imports). Run chunks of code using `# %%` cell delimiters or VS Code's "Execute Selection" (`Shift+Enter`). *Strongly recommended for in-person ARENA participants.*

3. **VS Code (notebooks)**. Same as Colab, but working from the `.ipynb` files in the cloned repo, with the `arena-env` kernel that the install script sets up. **Make a copy of the exercises notebook** before starting - otherwise pulling updates will overwrite your work.

**Important**: Don't mix notebook and website instructions! Each option is self-contained with slightly different setup code.

## Repo structure

```
.
├── arena_lib                  # code shared across chapters (notebook setup, test and plotting helpers)
├── chapter0_fundamentals
│   ├── exercises
│   │   ├── part1_ray_tracing
│   │   │   ├── 0.1_Ray_Tracing_exercises.ipynb
│   │   │   ├── 0.1_Ray_Tracing_solutions.ipynb
│   │   │   ├── solutions.py
│   │   │   ├── tests.py
│   │   │   └── utils.py
│   │   ├── part2_cnns
│   │   ⋮    ⋮
│   └── instructions
├── chapter1_transformer_interp
├── chapter2_rl
├── chapter3_llm_evals
├── chapter4_alignment_science
├── infrastructure             # master files the notebooks and these pages are generated from
├── install.sh                 # fallback for rented GPU machines (conda)
├── install_uv.sh              # setup for your own machine, or a GPU machine (uv)
├── pyproject.toml
└── requirements.txt
```

Each day has its own directory containing exercise/solution notebooks, `solutions.py`, and sometimes `tests.py` and `utils.py`.

## Exercise format

Each day typically takes ~1 day to complete and usually follows this rough structure: **Reading Material** → **Setup Code** → **Exercises** (several sections) → **Bonus** (optional).

Exercises come with difficulty/importance ratings and time estimates:

> ```yaml
> Difficulty: 🔴🔴⚪⚪⚪
> Importance: 🔵🔵🔵⚪⚪
>
> You should spend up to 10-15 minutes on this exercise.
> ```

**If you're spending significantly longer than suggested, use the provided solution and move on.** Getting stuck on one exercise can block progress through the course.

Solutions appear in dropdowns below exercises. **Use hints liberally** - they're designed to help you focus on what matters.

## VS Code setup

*Skip this section if using Colab (Option 1).*

### System requirements

- **GPU**: we recommend 16GB of VRAM, e.g. an **RTX A4000** - see pricing on [VastAI](https://vast.ai/pricing). The days that load bigger models check how much memory your GPU has, and switch to smaller or quantized models if it isn't enough, so every day runs on 16GB (only the activation capping section of [4.4] needs 24GB). A 12GB card such as the **RTX 3060** (about 11.5 GiB usable) is enough for most days: the [system requirements](/system-requirements/) page shows which ones need more.
- **NVIDIA driver**: version 580 or newer, because the PyTorch version that we install is built for CUDA 13. `nvidia-smi` shows the version.
- **RAM**: 16GB is plenty (rule of thumb: 2x VRAM).
- **Storage**: 50GB is enough for chapters 0, 2 and 3. Some days in chapters 1 and 4 download 30GB or more of model weights, and [1.3.1] downloads about 90GB: take 150GB for those chapters, and delete the models of earlier days if you run out: `hf cache ls` lists them, and `hf cache rm model/gpt2`, for example, deletes one.
- **Bandwidth**: 100Mbps+ recommended for downloading models/datasets.

The [system requirements](/system-requirements/) page lists, for each day, whether it needs a GPU, how much memory, how much it downloads, and which API keys.

<details id="gpu-comparison">
<summary>GPU comparison table (VastAI pricing)</summary>

| GPU Model        | VRAM | Performance (FP32 TFLOPS) | Cost (USD/hour) |
|------------------|------|---------------------------|-----------------|
| RTX A5000        | 24GB | 27.5                      | ~0.22 - 0.27    |
| **RTX A4000**    | 16GB | 20.6                      | ~0.15           |
| RTX 3090         | 24GB | 35.3                      | ~0.25 - 0.3     |
| RTX 3080         | 10GB | 29.2                      | ~0.20           |
| RTX 3070         | 8GB  | 19.8                      | ~0.11 - 0.16    |
| **RTX 3060**     | 12GB | 12.0                      | ~0.10 - 0.16    |

</details>

### Local setup

If your machine meets the requirements, clone the repo and run its install script (on Windows, from Git Bash):

```bash
git clone --depth 1 https://github.com/ARENA-education/ARENA_materials.git
cd ARENA_materials
./install_uv.sh --platform local
source .venv/bin/activate  # Windows (Git Bash): source .venv/Scripts/activate
```

The script needs `git` and `curl`, and installs [uv](https://docs.astral.sh/uv/) if you don't have it. It creates a Python 3.13 environment in `ARENA_materials/.venv` with everything in `requirements.txt`, installs `arena_lib` (code shared across chapters) into it so that every notebook can `import arena_lib`, and registers it as a Jupyter kernel called `arena-env`. It's safe to re-run, e.g. after pulling updates that change `requirements.txt`.

If you'd rather use your own environment (Python 3.12 or 3.13), run this from the `ARENA_materials` folder instead:

```bash
pip install -r requirements.txt
pip install -e .
```

On Windows, use the script above instead: pip's PyTorch can't use the GPU there.

If a notebook stops with *"its Python environment isn't set up"*, it's running in an environment without `arena_lib` installed: run one of the above, then restart the kernel.

**API keys**: put them in a `.env` file at the top of the repo (`ARENA_materials/.env`), one per line, e.g. `OPENROUTER_API_KEY=...`. The first notebook that needs a key creates this file from `.env.example` with every key commented out: uncomment the ones you need. The [system requirements](/system-requirements/) page lists which keys each day needs.

<details id="macos">
<summary>Tips for MacOS</summary>

- The install script leaves out `liger-kernel`, which needs CUDA. GPU-heavy sections are slower or need a cloud GPU.
- You don't need to set the device: the setup code picks `mps` by itself
- Enable CPU fallback: `PYTORCH_ENABLE_MPS_FALLBACK=1`
- For DataLoaders, add `multiprocessing_context="fork"` to avoid memory crashes

</details>

### Cloud VM setup

We recommend **VastAI** (cheapest, most flexible) or **Lambda Labs** (easiest setup). See the comparison table and provider-specific instructions below.

<table>
    <tr>
        <th>Feature</th>
        <th><a href="https://cloud.vast.ai/create/"><strong>VastAI</strong></a></th>
        <th><a href="https://www.runpod.io/"><strong>RunPod</strong></a></th>
        <th><a href="https://cloud.lambdalabs.com/"><strong>Lambda Labs</strong></a></th>
    </tr>
    <tr>
        <td><strong>Cost</strong></td>
        <td>Cheapest ($2/day when active)</td>
        <td>Mid-range</td>
        <td>Most expensive (~$0.70-2.00/hour)</td>
    </tr>
    <tr>
        <td><strong>Setup</strong></td>
        <td>Minimal pre-installed libraries</td>
        <td>Some pre-installed</td>
        <td>Most user-friendly, PyTorch pre-installed</td>
    </tr>
    <tr>
        <td><strong>Pausing</strong></td>
        <td>Easy pause, low idle costs</td>
        <td>Can pause</td>
        <td>Cannot pause without data loss</td>
    </tr>
</table>

<details id="lambda-labs">
<summary>Setup instructions for Lambda Labs</summary>

#### Instructions for signing up

Sign up for an account [here](https://lambdalabs.com/service/gpu-cloud).

Add an **SSH key** (Lambda Labs gives you an option to create one). Give it a name like `arena_key`.

When you create it, it will automatically be downloaded. The file may have a `.pem` extension - this is a common container format for keys or certificates.

#### VS Code remote-ssh extension

The [**remote ssh extension**](https://code.visualstudio.com/docs/remote/ssh) is very useful for abstracting away some of the messy command-line based details of SSH. You should install this extension now.

<img src="https://raw.githubusercontent.com/callummcdougall/computational-thread-art/master/example_images/misc/architecture-ssh.png" width="600">

At this point, the instructions differ between Windows and Linux/MacOS.

##### Windows

Having installed the SSH extension, Windows may have automatically created a `.ssh` folder for you, and it will be placed in `C:\Users\<user>` by default. If it hasn't done this, then you should create one yourself (you can do this from the Windows command prompt via `md C:\Users\<user>\.ssh`).

Move your downloaded SSH key into this folder. Then, set permissions on the SSH key:

* Right click on file, press "Properties", then go to the "Security" tab.
* Click "Advanced", then "Disable inheritance" in the window that pops up.

<img src="https://raw.githubusercontent.com/callummcdougall/computational-thread-art/master/example_images/misc/instruction1.png" width="500">

* Choose the first option "Convert inherited permissions…"

<img src="https://raw.githubusercontent.com/callummcdougall/computational-thread-art/master/example_images/misc/instruction2.png" width="500">

* Go back to the "Security" tab, click "Edit" to change permissions, and remove every user except the owner.
    * You can check who the owner is by going back to "Security -> Advanced" and looking for the "Owner" field at the top of the window.

##### Linux / MacOS

* Make your `.ssh` directory using the commands `mkdir -p ~/.ssh` then `chmod 700 ~/.ssh`.
* Set permissions on the key: `chmod 600 ~/.ssh/arena_key`

#### Launch your instance

Go back to the Lambda Labs website, navigate to "instances", and click "Launch instance".

You'll see several options, some of them might be greyed out if unavailable. An A10 (24GB) is enough for every day of this course, so you don't need an A100.

Enter your SSH key name. Choose a region (your choice here doesn't really matter for our purposes).

Once you finish this process, you should see your GPU instance is running (and see information like the user & IP address which we'll need later):

<img src="https://raw.githubusercontent.com/callummcdougall/computational-thread-art/master/example_images/misc/gpu_instance.png" width="700">

#### Connect to your instance

Now, you should set up a **config file** (which gives you a way to connect to your instance in a new window without the need for long command line arguments). Open the command palette (this is `Ctrl + Shift + P` for Windows, `Cmd + Shift + P` for Mac), search for the option "Open SSH Configuration File...", then click on the option `C:\\Users\\<user>\\.ssh\\config` for Windows / `~/.ssh/config` for Linux/MacOS. If you haven't used this file before, then an empty config file will open. You should copy in the following instructions:

```c
Host arena
    HostName <ip-address>
    IdentityFile <path-to-ssh-key>
    User <user>
```

where `<ip-address>` and `<user>` come from the **SSH LOGIN** field in the image above, and `<path-to-ssh-key>` is the path at which you saved the SSH key. For example, in my case this would look like:

```c
Host arena
    HostName 150.136.64.192
    IdentityFile C:/Users/calsm/.ssh/arena_key
    User ubuntu
```

Next, open the command palette again and search for "Connect to Host...". When you select this, the host `arena` should appear as one of the hosts - choose this option. A new VS Code window will open up. If you're asked if you want to install the recommended extensions for Python, click yes. If you're asked to choose an OS (Windows, Mac or Linux), choose Linux. When this is done, click on the file explorer icon in the top-left, and open the default directory (this will probably be `ubuntu` or `root`, depending on which provider you're using).

And there you go - you're all set!

</details>

<details id="runpod">
<summary>Setup instructions for RunPod</summary>

#### Instructions for signing up

Sign up for an account [here](https://www.runpod.io/console/signup).

If you don't have a private/public **SSH key pair**, then create one by running the command `ssh-keygen -t ed25519` (in Windows PowerShell if you're using Windows, or Terminal if you're using Linux / MacOS). This generates a private key (saved as `id_ed25519` by default) and a public key (saved as `id_ed25519.pub` by default). You can add a key name by running `ssh-keygen -t ed25519 -f ~/.ssh/arena_key`, which saves the private key as `arena_key` and the public key as `arena_key.pub`. Make sure you know where it was generated (later in the instructions, you'll move it into the right folder).

Now add the public key (including `user@hostname`) to RunPod in Account → Settings → SSH Public Keys.

<br>

#### VS Code remote-ssh extension

The [**remote ssh extension**](https://code.visualstudio.com/docs/remote/ssh) is very useful for abstracting away some of the messy command-line based details of SSH. You should install this extension now.

<img src="https://raw.githubusercontent.com/callummcdougall/computational-thread-art/master/example_images/misc/architecture-ssh.png" width="600">

At this point, the instructions differ between Windows and Linux/MacOS.

##### Windows

Having installed the SSH extension, Windows may have automatically created a `.ssh` folder for you, and it will be placed in `C:\Users\<user>` by default. If it hasn't done this, then you should create one yourself (you can do this from the Windows command prompt via `md C:\Users\<user>\.ssh`).

Move your downloaded SSH key into this folder. Then, set permissions on the SSH key:

* Right click on file, press "Properties", then go to the "Security" tab.
* Click "Advanced", then "Disable inheritance" in the window that pops up.

<img src="https://raw.githubusercontent.com/callummcdougall/computational-thread-art/master/example_images/misc/instruction1.png" width="500">

* Choose the first option "Convert inherited permissions…"

<img src="https://raw.githubusercontent.com/callummcdougall/computational-thread-art/master/example_images/misc/instruction2.png" width="500">

* Go back to the "Security" tab, click "Edit" to change permissions, and remove every user except the owner.
    * You can check who the owner is by going back to "Security -> Advanced" and looking for the "Owner" field at the top of the window.

##### Linux / MacOS

* Make your `.ssh` directory using the commands `mkdir -p ~/.ssh` then `chmod 700 ~/.ssh`.
* Set permissions on the key: `chmod 600 ~/.ssh/arena_key`

#### Launch your instance

Go back to the RunPod website, and navigate to "Community Cloud". You'll see several options, some of them might be greyed out if unavailable. An RTX A4000 (16GB) or RTX A5000 (24GB) is enough for this course, so you don't need an A100 (see [System requirements](#system-requirements)).

Click "Deploy" on your chosen machine. A new options menu will open. Do the following:

* You can click on the "Customize Deployment" button, to give yourself more storage (I usually go with 50GB on Container Disk (Temporary) and 50GB on Volume Disk (Persistent), or 150GB on **Volume Disk** for chapters 1 and 4. You might be told that there isn't enough capacity when you try to deploy, in which case go back to this menu and make the amount smaller). Click "Set Overrides".
* In the "Type to search for a template" option, choose a recent PyTorch 2.x template (the course's `requirements.txt` installs `torch>=2.11` regardless).
* Click "Continue", then "Deploy" - this should launch your instance.

Once you finish this process, you should see your GPU instance is running, when you navigate to "Pods" on the left hand sidebar:

<img src="https://raw.githubusercontent.com/callummcdougall/computational-thread-art/master/example_images/misc/runpod-instructions.png" width="980">

Note, you can click on the purple dropdown button on the right, press "Connect", and then "TCP Port Mappings" to get more information about your instance, which we'll need for later. This should look something like:

<img src="https://raw.githubusercontent.com/callummcdougall/computational-thread-art/master/example_images/misc/runpod-instructions-2.png" width="480">

#### Connect to your instance

Now, you should set up a **config file** (which gives you a way to connect to your instance in a new window without the need for long command line arguments). Open the command palette (this is `Ctrl + Shift + P` for Windows, `Cmd + Shift + P` for Mac), search for the option "Open SSH Configuration File...", then click on the option `C:\\Users\\<user>\\.ssh\\config` for Windows / `~/.ssh/config` for Linux/MacOS. If you haven't used this file before, then an empty config file will open. You should copy in the following instructions:

```c
Host arena
    HostName <ip-address>
    User root
    IdentityFile <path-to-ssh-key>
    Port <port>
```

where `<ip-address>` and `<port>` are found from the information in the image above, and `<path-to-ssh-key>` is the path at which you saved the SSH key. For example, in my case this would look like:

```c
Host arena
    HostName 104.255.9.187
    User root
    IdentityFile C:/Users/calsm/.ssh/arena_key
    Port 13212
```

Next, open the command palette again and search for "Connect to Host...". When you select this, the host `arena` should appear as one of the hosts - choose this option. A new VS Code window will open up. If you're asked if you want to install the recommended extensions for Python, click yes. If you're asked to choose an OS (Windows, Mac or Linux), choose Linux. When this is done, click on the file explorer icon in the top-left, and open the folder `/workspace`.

And there you go - you're all set!

</details>

<details id="vastai">
<summary>Setup instructions for VastAI</summary>

#### Instructions for signing up

Sign up for an account [here](https://cloud.vast.ai/) and click "SIGN IN".

Add an **SSH key**, by running the command `ssh-keygen -t ed25519` (in Windows PowerShell if you're using Windows, or Terminal if you're using Linux / MacOS). Give it a name like `arena_key` (we will refer to this as `arena_key` from now on). Make sure you know where it was generated (later in the instructions, you'll move it into the right folder).

<br>

#### VS Code remote-ssh extension

The [**remote ssh extension**](https://code.visualstudio.com/docs/remote/ssh) is very useful for abstracting away some of the messy command-line based details of SSH. You should install this extension now.

<img src="https://raw.githubusercontent.com/callummcdougall/computational-thread-art/master/example_images/misc/architecture-ssh.png" width="600">

At this point, the instructions differ between Windows and Linux/MacOS.

##### Windows

Having installed the SSH extension, Windows may have automatically created a `.ssh` folder for you, and it will be placed in `C:\Users\<user>` by default. If it hasn't done this, then you should create one yourself (you can do this from the Windows command prompt via `md C:\Users\<user>\.ssh`).

Move your downloaded SSH key into this folder. Then, set permissions on the SSH key:

* Right click on file, press "Properties", then go to the "Security" tab.
* Click "Advanced", then "Disable inheritance" in the window that pops up.

<img src="https://raw.githubusercontent.com/callummcdougall/computational-thread-art/master/example_images/misc/instruction1.png" width="500">

* Choose the first option "Convert inherited permissions…"

<img src="https://raw.githubusercontent.com/callummcdougall/computational-thread-art/master/example_images/misc/instruction2.png" width="500">

* Go back to the "Security" tab, click "Edit" to change permissions, and remove every user except the owner.
    * You can check who the owner is by going back to "Security -> Advanced" and looking for the "Owner" field at the top of the window.

##### Linux / MacOS

* Make your `.ssh` directory using the commands `mkdir -p ~/.ssh` then `chmod 700 ~/.ssh`.
* Set permissions on the key: `chmod 600 ~/.ssh/arena_key`

<br>

#### Launch your instance

Navigate in the sidebar to "Account", and copy your ssh key into the "Change SSH Keys" text box. Click "SET SSH KEY".

<img src="https://raw.githubusercontent.com/callummcdougall/computational-thread-art/master/example_images/misc/vastai_img/keys.png" width="600">

Navigate in the sidebar to "Search". You'll see several options available to rent,
and sliders to filter by GPU type, RAM, HDD space, etc.

Filter by

* at least 50GB of disk space, or 150GB for chapters 1 and 4. This slider also sets the size of your disk, which you can't change later
* at least 100Mbps of bandwidth
* One of the GPUs in the above table (RTX 3000-series, A4000, A5000).
* a "Min Cuda Version" (under "Machine Options") of 13.0: this means that the machine's NVIDIA driver is new enough for our PyTorch version

Click "Rent" to spin up your machine.

You can view the state of the machine under the "Instances" tab.

<img src="https://raw.githubusercontent.com/callummcdougall/computational-thread-art/master/example_images/misc/vastai_img/node3.png" width="600">

You can also get information about your instance by clicking the blue "Open SSH Interface" button - we'll need this information for later. You should see something like this:

<img src="https://raw.githubusercontent.com/callummcdougall/computational-thread-art/master/example_images/misc/vastai_img/ip.png" width="600">

#### Connect to your instance

Now, you should set up a **config file** (which gives you a way to connect to your instance in a new window without the need for long command line arguments). Open the command palette (this is `Ctrl + Shift + P` for Windows, `Cmd + Shift + P` for Mac), search for the option "Open SSH Configuration File...", then click on the option `C:\\Users\\<user>\\.ssh\\config` for Windows / `~/.ssh/config` for Linux/MacOS. If you haven't used this file before, then an empty config file will open. You should copy in the following instructions:

```c
Host arena
    HostName <ip-address>
    User <user>
    IdentityFile <path-to-ssh-key>
    Port <port>
```

where `<ip-address>`, `<user>` and `<port>` are found from the information in the image above (in the "Direct ssh connect" line), and `<path-to-ssh-key>` is the path at which you saved the SSH key. For example, in my case this would look like:

```c
Host arena
    HostName 188.241.30.201
    User root
    IdentityFile C:/Users/calsm/.ssh/arena_key
    Port 41212
```

Next, open the command palette again and search for "Connect to Host...". When you select this, the host `arena` should appear as one of the hosts - choose this option. A new VS Code window will open up. If you're asked if you want to install the recommended extensions for Python, click yes. If you're asked to choose an OS (Windows, Mac or Linux), choose Linux. When this is done, click on the file explorer icon in the top-left, and open the default directory (this will probably be `ubuntu` or `root`, depending on which provider you're using).

And there you go - you're all set!

</details>

<details id="workspace-setup">
<summary>Workspace setup (all providers)</summary>

After connecting to your VM, open the VS Code terminal (`Ctrl+Backtick` / `Cmd+Backtick`) and run:

```bash
# RunPod only (stopping the pod deletes everything outside this folder):
cd /workspace

git clone --depth 1 https://github.com/ARENA-education/ARENA_materials.git

# RunPod (logged in as root):
bash ARENA_materials/install_uv.sh
# VastAI, Lambda Labs (installs missing system packages with sudo):
bash ARENA_materials/install_uv.sh --platform vastai
```

This creates a Python 3.13 environment in `ARENA_materials/.venv` with everything in `requirements.txt` and `arena_lib`, registers it as the Jupyter kernel `arena-env`, and activates it in every new terminal. API keys go in a `.env` file, as in [Local setup](#local-setup). Optional: [arena-llm-context](https://github.com/callummcdougall/arena-llm-context) has papers and code for chapters 1 and 4 that you can give to an LLM (1.8 GB).

On RunPod, open the folder `/workspace/ARENA_materials` in VS Code. After you stop and start a pod, run the install script again: your work and the downloaded models are still there.

Install the **Python** and **Jupyter** extensions (and optionally **Ruff** for autoformatting).

Once complete, choose the kernel `arena-env` in a notebook, or `ARENA_materials/.venv` as your Python interpreter (Command Palette → "Python: Select Interpreter").

Verify your GPU with `nvidia-smi` or `torch.cuda.get_device_name()`.

</details>

## Feedback

Report bugs or suggestions in the [Slack group](https://arena-education.github.io/ARENA_img/slack.html) (`errata` or `suggestions` channels). PRs are welcome: edit the source files (the section's master file `infrastructure/chapters/**/master_X_Y.py`, or the hand-written `tests.py` / `utils.py` / helper files), never the generated ones; see [Submitting PRs](https://github.com/ARENA-education/ARENA_materials#submitting-prs) for how.
