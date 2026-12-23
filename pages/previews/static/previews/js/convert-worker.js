/**
 * The content repo's converter, run in the reader's browser: what a master file's page will be, without waiting
 * for a commit and the checks.
 *
 * review.js uses it to show an edit to a code cell as the website will show it. What a code cell becomes on a page
 * (which lines are the exercise, which the solution's dropdown, which are hidden, what is uncommented) is the
 * converter's to say, in some eight hundred lines of Python that change with the course: so it is the converter
 * itself that runs, on Pyodide (Python built for browsers), in this worker, where it can stall nothing and reach
 * nothing of the page. It is run as the content repo's checks run it: `main.py --chapters=<day> ...`, with the
 * source map on, in a made-up repository holding only the converter and this one master file.
 *
 * In:  { n, day: "1.3.2", master: "infrastructure/chapters/.../master_1_3_2.py", text: the master file's text,
 *        files: { path: text } }   (the converter and what it reads, from /api/review/converter/: sent once)
 * Out: { n, ok: true, marked: the page with its source-map markers } or { n, ok: false, error }
 */
/* global loadPyodide, importScripts */
var PYODIDE = "https://cdn.jsdelivr.net/pyodide/v0.27.7/full/";
var PACKAGES = ["tabulate", "markdown-it-py"];  // (with pyyaml, what the content repo's check installs)

var DRIVER = [
  "import io, os, runpy, shutil, sys, contextlib",
  "from pathlib import Path",
  "",
  "ROOT = Path('/repo')",
  "CORE = ROOT / 'infrastructure' / 'core'",
  "",
  "def convert(day, master, text):",
  "    import yaml",
  "    if str(CORE) not in sys.path:",
  "        sys.path.insert(0, str(CORE))",
  "    os.chdir(CORE)",
  "    chapters = ROOT / 'infrastructure' / 'chapters'",
  "    shutil.rmtree(chapters, ignore_errors=True)",
  "    path = ROOT / master",
  "    path.parent.mkdir(parents=True, exist_ok=True)",
  "    path.write_text(text, encoding='utf-8')",
  "    # main.py checks that every day in the requirements table has a master file: the other days get an empty one",
  "    others = chapters / '_other_days'",
  "    others.mkdir(parents=True, exist_ok=True)",
  "    for name in yaml.safe_load((CORE / 'system_requirements.yaml').read_text(encoding='utf-8')):",
  "        stub = 'master_' + str(name).replace('.', '_') + '.py'",
  "        if stub != path.name:",
  "            (others / stub).write_text('')",
  "    config = yaml.safe_load((CORE / 'config.yaml').read_text(encoding='utf-8'))",
  "    for name in config.get('chapter_names', {}).values():",
  "        (ROOT / name / 'instructions' / 'pages').mkdir(parents=True, exist_ok=True)",
  "        (ROOT / name / 'exercises').mkdir(parents=True, exist_ok=True)",
  "    out = ROOT / 'source-map'",
  "    shutil.rmtree(out, ignore_errors=True)",
  "    os.environ['ARENA_SOURCE_MAP_DIR'] = str(out)",
  "    sys.argv = ['main.py', '--chapters=' + day, '--use_py=true', '--generate_files=true', '--overwrite=true',",
  "                '--verbose=false', '--ruff_format=false']",
  "    said = io.StringIO()",
  "    code = 0",
  "    with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):",
  "        try:",
  "            runpy.run_path(str(CORE / 'main.py'), run_name='__main__')",
  "        except SystemExit as e:",
  "            code = e.code or 0",
  "        except BaseException as e:",
  "            code = 1",
  "            print(type(e).__name__ + ': ' + str(e))",
  "    pages = sorted(out.rglob('*.md')) if out.is_dir() else []",
  "    log = [line for line in said.getvalue().splitlines() if line.strip() and line[:1] not in '│┌└├=']",
  "    bad = [line for line in log if 'ERROR' in line or 'Error' in line]",
  "    if code or bad or not pages:",
  "        return {'ok': False, 'error': ' '.join((bad or log)[-2:])[:600] or 'the converter wrote no page'}",
  "    return {'ok': True, 'marked': pages[0].read_text(encoding='utf-8')}",
].join("\n");

var ready = null;
function start(files) {
  importScripts(PYODIDE + "pyodide.js");
  return loadPyodide({ indexURL: PYODIDE }).then(function (py) {
    return py.loadPackage(["pyyaml", "micropip"]).then(function () {
      return py.runPythonAsync("import micropip\nawait micropip.install(" + JSON.stringify(PACKAGES) + ")");
    }).then(function () {
      Object.keys(files).forEach(function (path) {
        var full = "/repo/" + path;
        py.FS.mkdirTree(full.slice(0, full.lastIndexOf("/")));
        py.FS.writeFile(full, files[path]);
      });
      py.runPython(DRIVER);
      return py;
    });
  });
}

self.onmessage = function (ev) {
  var ask = ev.data;
  if (!ready) {
    if (!ask.files) { self.postMessage({ n: ask.n, ok: false, error: "the converter wasn't sent" }); return; }
    try { ready = start(ask.files); } catch (e) { ready = Promise.reject(e); }
  }
  ready.then(function (py) {
    var result = py.globals.get("convert")(ask.day, ask.master, ask.text);
    var said = result.toJs({ dict_converter: Object.fromEntries });
    result.destroy();
    self.postMessage({ n: ask.n, ok: !!said.ok, marked: said.marked, error: said.error });
  }).catch(function (e) {
    self.postMessage({ n: ask.n, ok: false, error: "couldn't run the converter here (" + String(e && e.message || e).slice(0, 300) + ")" });
  });
};
