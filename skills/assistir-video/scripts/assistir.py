#!/usr/bin/env python3
"""Assistir vídeo: transcreve (faster-whisper), extrai quadros por cena,
monta folha de contato e quadros em resolução cheia, e gera um relatorio.md
em linha do tempo. Tudo local; só o download do vídeo usa a rede."""
import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
from pathlib import Path

LIMIAR_CENA = 0.20
DEDUP_THUMB = 16
DEDUP_LIMITE = 2.0
MIN_CENAS = 8
LARGURA_Q = 540
CEL_W = 240
COLUNAS = 6
GANCHO = (0.5, 1.5, 3.0)
MAX_CHEIOS = 8
GATILHOS = {"olha", "aqui", "isso", "veja", "repara", "esse", "essa", "look",
            "here", "this", "numero", "numeros"}


def aviso(msg):
    print(f"[aviso] {msg}", file=sys.stderr, flush=True)


def info(msg):
    print(f"[assistir] {msg}", file=sys.stderr, flush=True)


def rodar(cmd, check=True):
    r = subprocess.run([str(c) for c in cmd], capture_output=True)
    out = r.stdout.decode("utf-8", "replace")
    err = r.stderr.decode("utf-8", "replace")
    if check and r.returncode != 0:
        raise SystemExit(f"Falhou: {cmd[0]} (código {r.returncode})\n{err[-1500:]}")
    return r.returncode, out, err


def fmt(t):
    t = round(max(t, 0.0), 1)
    m = int(t // 60)
    return f"{m:02d}:{t - 60 * m:04.1f}"


def tempo(v):
    if v is None or str(v).strip() == "":
        return None
    try:
        nums = [float(p) for p in str(v).strip().split(":")]
    except ValueError:
        raise SystemExit(f"Tempo inválido: {v}")
    total = 0.0
    for n in nums:
        total = total * 60 + n
    return total


def slugify(s, n=40):
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-zA-Z0-9]+", "-", s).strip("-").lower()
    return (s[:n].strip("-")) or "video"


def posix(p):
    return str(Path(p).resolve()).replace("\\", "/")


def amostra_uniforme(itens, n):
    """Escolhe n itens espaçados, mantendo o primeiro e o último."""
    if n >= len(itens):
        return list(itens)
    if n <= 1:
        return [itens[0]]
    idx = sorted({round(i * (len(itens) - 1) / (n - 1)) for i in range(n)})
    return [itens[i] for i in idx]


# ---------------------------------------------------------------- fonte
def sonda(arquivo):
    _, out, _ = rodar(["ffprobe", "-v", "error", "-print_format", "json",
                       "-show_format", "-show_streams", arquivo])
    d = json.loads(out)
    v = next((s for s in d["streams"] if s.get("codec_type") == "video"), None)
    a = next((s for s in d["streams"] if s.get("codec_type") == "audio"), None)
    if not v:
        raise SystemExit("O arquivo não tem faixa de vídeo.")
    dur = float(d["format"].get("duration") or v.get("duration") or 0)
    if dur <= 0:
        raise SystemExit("Não consegui ler a duração do vídeo.")
    return {"duracao_s": dur, "largura": v.get("width"), "altura": v.get("height"),
            "fps": v.get("avg_frame_rate"), "codec": v.get("codec_name"),
            "tem_audio": bool(a), "tamanho_bytes": int(d["format"].get("size") or 0)}


def baixar(url, saida_base):
    _, out, _ = rodar(["yt-dlp", "-q", "--no-warnings", "--no-playlist", "-J", url])
    j = json.loads(out)
    slug = slugify(j.get("title") or j.get("id") or "video") + "-" + slugify(str(j.get("id", "")), 20)
    pasta = saida_base / slug
    pasta.mkdir(parents=True, exist_ok=True)
    info(f"baixando para {pasta}")
    rodar(["yt-dlp", "-q", "--no-warnings", "--no-playlist",
           "-f", "bv*+ba/b", "-S", "res:1080",  # res olha o lado menor: Reel em pé 1080x1920 entra
           "--merge-output-format", "mp4",
           "-o", str(pasta / "video.%(ext)s"), url])
    arqs = [p for p in pasta.glob("video.*") if p.suffix.lower() in (".mp4", ".mkv", ".webm", ".mov")]
    if not arqs:
        raise SystemExit("O yt-dlp terminou sem gerar o arquivo de vídeo.")
    meta = {
        "titulo": j.get("title"), "autor": j.get("uploader") or j.get("channel"),
        "data": j.get("upload_date"), "duracao_s": j.get("duration"),
        "views": j.get("view_count"), "curtidas": j.get("like_count"),
        "comentarios": j.get("comment_count"), "descricao": j.get("description"),
        "url": j.get("webpage_url") or url, "id": j.get("id"),
    }
    return pasta, arqs[0], meta


# ---------------------------------------------------------- transcrição
def dll_gpu():
    import importlib.util
    try:
        spec = importlib.util.find_spec("nvidia")
    except Exception:
        spec = None
    if not spec or not spec.submodule_search_locations:
        return
    for base in spec.submodule_search_locations:
        for sub in ("cublas", "cudnn"):
            b = Path(base) / sub / "bin"
            if b.is_dir():
                try:
                    os.add_dll_directory(str(b))
                except (AttributeError, OSError):
                    pass
                os.environ["PATH"] = str(b) + os.pathsep + os.environ.get("PATH", "")


def transcrever(video, ini, dur, idioma, tmp, avisos):
    wav = tmp / "audio.wav"
    rodar(["ffmpeg", "-y", "-hide_banner", "-nostdin", "-ss", ini, "-t", dur, "-i", video,
           "-vn", "-ac", "1", "-ar", "16000", wav])
    dll_gpu()
    from faster_whisper import WhisperModel

    def passo(device, compute):
        m = WhisperModel("large-v3", device=device, compute_type=compute)
        segs, inf = m.transcribe(str(wav), language=idioma, word_timestamps=True, beam_size=5)
        saida = []
        for s in segs:
            saida.append({
                "inicio": round(s.start + ini, 2), "fim": round(s.end + ini, 2),
                "texto": s.text.strip(),
                "palavras": [{"inicio": round(w.start + ini, 2), "fim": round(w.end + ini, 2),
                              "palavra": w.word.strip(), "prob": round(w.probability, 3)}
                             for w in (s.words or [])],
            })
        return saida, inf

    try:
        info("transcrevendo na GPU (large-v3)")
        segs, inf = passo("cuda", "float16")
        disp = "GPU (cuda, float16)"
    except Exception as e:
        txt = str(e).strip()
        motivo = txt.splitlines()[0][:160] if txt else type(e).__name__
        avisos.append(f"Transcrição rodou em CPU int8 (GPU falhou: {motivo}). Levou mais tempo.")
        aviso(avisos[-1])
        segs, inf = passo("cpu", "int8")
        disp = "CPU (int8)"
    return segs, {"idioma": getattr(inf, "language", idioma), "dispositivo": disp}


# --------------------------------------------------------------- quadros
def extrai_em(video, t, destino, largura=None):
    cmd = ["ffmpeg", "-y", "-hide_banner", "-nostdin", "-ss", f"{max(t, 0):.3f}", "-i", video,
           "-frames:v", "1", "-an"]
    if largura:
        cmd += ["-vf", f"scale={largura}:-2", "-q:v", "3"]
    cmd.append(destino)
    rodar(cmd)
    return Path(destino).exists()


def miniatura(caminho):
    try:
        from PIL import Image
    except ImportError:
        r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(caminho), "-vf",
                            f"scale={DEDUP_THUMB}:{DEDUP_THUMB}", "-f", "rawvideo",
                            "-pix_fmt", "rgb24", "-"], capture_output=True)
        return r.stdout
    with Image.open(caminho) as im:
        return im.convert("RGB").resize((DEDUP_THUMB, DEDUP_THUMB), Image.BILINEAR).tobytes()


def diferenca(a, b):
    if not a or not b or len(a) != len(b):
        return 999.0
    return sum(abs(x - y) for x, y in zip(a, b)) / len(a)


def cenas(video, ini, dur, tmp):
    pasta = tmp / "cenas"
    pasta.mkdir()
    vf = f"select='eq(n,0)+gt(scene,{LIMIAR_CENA:.2f})',showinfo,scale={LARGURA_Q}:-2"
    _, _, err = rodar(["ffmpeg", "-hide_banner", "-nostdin", "-ss", ini, "-t", dur, "-i", video,
                       "-an", "-vf", vf, "-fps_mode", "vfr", "-q:v", "3", pasta / "s_%05d.jpg"])
    tempos = [float(m.group(1)) for m in re.finditer(r"showinfo.*?pts_time:([0-9.]+)", err)]
    arqs = sorted(pasta.glob("s_*.jpg"))
    if not arqs or len(tempos) < len(arqs):
        raise SystemExit("Não consegui ler os tempos reais das cenas (showinfo). Abortando para não rotular quadros errados.")
    return [(t + ini, a) for t, a in zip(tempos, arqs)]


# ------------------------------------------------------------------ folha
def fonte(tam):
    from PIL import ImageFont
    for nome in ("arial.ttf", "DejaVuSans.ttf", "segoeui.ttf"):
        try:
            return ImageFont.truetype(nome, tam)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=tam)
    except TypeError:
        return ImageFont.load_default()


def folhas(quadros, pasta, avisos):
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        avisos.append("Pillow não está instalado: a folha de contato não foi gerada.")
        return []
    if not quadros:
        return []
    with Image.open(quadros[0][1]) as im0:
        cel_h = round(im0.height * CEL_W / im0.width)
    linhas = max(1, min(6, 1900 // cel_h))
    por = COLUNAS * linhas
    ft = fonte(18)
    saidas = []
    for n, ini in enumerate(range(0, len(quadros), por), start=1):
        lote = quadros[ini:ini + por]
        nl = math.ceil(len(lote) / COLUNAS)
        tela = Image.new("RGB", (COLUNAS * CEL_W, nl * cel_h), (0, 0, 0))
        d = ImageDraw.Draw(tela)
        for i, (t, p) in enumerate(lote):
            x, y = (i % COLUNAS) * CEL_W, (i // COLUNAS) * cel_h
            with Image.open(p) as im:
                tela.paste(im.convert("RGB").resize((CEL_W, cel_h)), (x, y))
            txt = fmt(t)
            bb = d.textbbox((0, 0), txt, font=ft)
            w, h = bb[2] - bb[0], bb[3] - bb[1]
            d.rectangle([x, y, x + w + 10, y + h + 10], fill=(0, 0, 0))
            d.text((x + 5, y + 3 - bb[1]), txt, fill=(255, 255, 255), font=ft)
        nome = pasta / ("folha.jpg" if n == 1 else f"folha-{n}.jpg")
        tela.save(nome, quality=88)
        saidas.append(nome)
    return saidas


# ------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description="Assistir vídeo: transcrição + quadros + relatório.")
    ap.add_argument("fonte", help="URL (Instagram, YouTube...) ou arquivo local")
    ap.add_argument("--saida", default="referencias")  # um lugar só para todas as referências
    ap.add_argument("--inicio")
    ap.add_argument("--fim")
    ap.add_argument("--momentos", default="")
    ap.add_argument("--teto", type=int)
    ap.add_argument("--sem-transcricao", action="store_true")
    ap.add_argument("--idioma", default=None)
    ap.add_argument("--desmontar", action="store_true", help="depois de assistir, desmonta para recriar (planos, ritmo, BPM com música separada)")
    a = ap.parse_args()

    eh_url = bool(re.match(r"https?://", a.fonte))
    for ferr in ("ffmpeg", "ffprobe") + (("yt-dlp",) if eh_url else ()):
        if not shutil.which(ferr):
            raise SystemExit(f"{ferr} não está no PATH.")
    t0 = time.time()
    base = Path(a.saida)
    base.mkdir(parents=True, exist_ok=True)
    avisos = []

    if eh_url:
        pasta, video, meta = baixar(a.fonte, base)
    else:
        video = Path(a.fonte)
        if not video.is_file():
            raise SystemExit(f"Arquivo não encontrado: {a.fonte}")
        pasta = base / slugify(video.stem)
        pasta.mkdir(parents=True, exist_ok=True)
        meta = {"titulo": video.stem, "arquivo": posix(video)}
    tec = sonda(str(video))
    meta.update(tec)
    video = str(video)

    ini = tempo(a.inicio) or 0.0
    fim = min(tempo(a.fim) if a.fim else tec["duracao_s"], tec["duracao_s"])
    dur = fim - ini
    if dur <= 0.5:
        raise SystemExit("Trecho inválido: --fim precisa ser maior que --inicio e dentro da duração.")
    meta["trecho"] = {"inicio_s": ini, "fim_s": fim}
    (pasta / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    tmp = Path(tempfile.mkdtemp(prefix="assistir_"))
    try:
        # 2. transcrição
        segs, tr = [], None
        if a.sem_transcricao:
            avisos.append("Transcrição desligada por --sem-transcricao.")
        elif not tec["tem_audio"]:
            avisos.append("O vídeo não tem faixa de áudio: sem transcrição.")
        else:
            segs, tr = transcrever(video, ini, dur, a.idioma, tmp, avisos)
            (pasta / "transcricao.json").write_text(json.dumps(
                {"idioma": tr["idioma"], "dispositivo": tr["dispositivo"], "segmentos": segs},
                ensure_ascii=False, indent=2), encoding="utf-8")
            (pasta / "transcricao.md").write_text(
                "\n".join(f"[{fmt(s['inicio'])}] {s['texto']}" for s in segs) + "\n", encoding="utf-8")

        # 3. quadros por cena
        info("detectando cenas")
        bruto = cenas(video, ini, dur, tmp)
        n_detectadas = len(bruto)
        mantidos, ultima, desc_dedup = [], None, 0
        for t, p in bruto:
            m = miniatura(p)
            if ultima is not None and diferenca(ultima, m) <= DEDUP_LIMITE:
                desc_dedup += 1
                continue
            mantidos.append((t, p))
            ultima = m
        if a.teto:
            teto = a.teto
        elif dur <= 30:
            teto = 40
        elif dur <= 60:
            teto = 50
        elif dur <= 180:
            teto = 60
        elif dur <= 600:
            teto = 80
        else:
            teto = 100
        origem = "corte de cena"
        desc_teto = 0
        if len(mantidos) < MIN_CENAS:
            n = min(teto, max(MIN_CENAS, math.ceil(dur / 2.0)))
            avisos.append(f"Cobertura esparsa: só {len(mantidos)} cenas distintas (mínimo {MIN_CENAS}); "
                          f"usei {n} quadros em amostragem uniforme. Mudança sutil entre eles pode passar.")
            mantidos = []
            origem = "amostra uniforme"
            for i in range(n):
                t = ini + i * max(dur - 0.3, 0.0) / max(n - 1, 1)
                p = tmp / f"u_{i:04d}.jpg"
                if extrai_em(video, t, p, LARGURA_Q):
                    mantidos.append((t, p))
        elif len(mantidos) > teto:
            novo = amostra_uniforme(mantidos, teto)
            desc_teto = len(mantidos) - len(novo)
            mantidos = novo
            avisos.append(f"Teto de {teto} quadros: {desc_teto} cenas descartadas por amostragem uniforme.")
        qdir = pasta / "quadros"
        if qdir.exists():
            shutil.rmtree(qdir)
        qdir.mkdir()
        quadros = []
        for t, p in mantidos:
            dest = qdir / f"q_{t:06.1f}.jpg"
            if dest.exists():
                desc_dedup += 1
                continue
            shutil.copy(p, dest)
            quadros.append((t, dest))

        # 4. folha
        for velha in list(pasta.glob("folha*.jpg")):
            velha.unlink()
        lista_folhas = folhas(quadros, pasta, avisos)

        # 5. cheios
        cdir = pasta / "cheios"
        if cdir.exists():
            shutil.rmtree(cdir)
        cdir.mkdir()
        pedidos = []
        for x in [m for m in a.momentos.split(",") if m.strip()]:
            t = tempo(x)
            if ini <= t <= fim:
                pedidos.append((t, "momento pedido"))
            else:
                avisos.append(f"Momento {x} fora do trecho analisado; ignorado.")
        for g in GANCHO:
            if ini + g < fim:
                pedidos.append((ini + g, "gancho"))
        vagas = MAX_CHEIOS - len(pedidos)
        if vagas > 0 and segs:
            cand = []
            for s in segs:
                for w in s["palavras"]:
                    tok = unicodedata.normalize("NFKD", w["palavra"]).encode("ascii", "ignore").decode()
                    tok = re.sub(r"[^a-z]", "", tok.lower())
                    if tok in GATILHOS and all(abs(w["inicio"] - t) > 1.0 for t, _ in pedidos):
                        cand.append((w["inicio"], f'palavra-gatilho "{tok}"'))
            if cand:
                pedidos += amostra_uniforme(cand, vagas)
        pedidos.sort()
        cheios = []
        for t, motivo in pedidos:
            dest = cdir / f"cheio_{t:06.1f}.png"
            if dest.exists():
                continue
            if extrai_em(video, t, dest):
                cheios.append((t, dest, motivo))

        # 6. relatório
        linhas = [(s["inicio"], 2, f"[{fmt(s['inicio'])}] {s['texto']}") for s in segs]
        for t, p in quadros:
            linhas.append((t, 0, f"[{fmt(t)}] 🖼 quadro {p.name} ({origem})"))
        for t, p, mot in cheios:
            linhas.append((t, 1, f"[{fmt(t)}] 🔍 {p.name} ({mot})"))
        linhas.sort(key=lambda x: (x[0], x[1]))
        R = [f"# Relatório: {meta.get('titulo') or Path(video).stem}", ""]
        for k, rot in (("autor", "Autor"), ("data", "Data"), ("url", "Link"), ("views", "Views"),
                       ("curtidas", "Curtidas")):
            if meta.get(k) not in (None, ""):
                R.append(f"- {rot}: {meta[k]}")
        parcial = ini > 0 or fim < tec["duracao_s"] - 0.05
        R.append(f"- Duração: {fmt(tec['duracao_s'])} ({tec['largura']}x{tec['altura']})"
                 + (f"; trecho analisado {fmt(ini)} a {fmt(fim)}" if parcial else ""))
        if tr:
            R.append(f"- Transcrição: {tr['dispositivo']}, idioma {tr['idioma']}")
        if meta.get("descricao"):
            R += ["- Descrição do post:", "", "  > " + str(meta["descricao"]).strip().replace("\n", "\n  > "), ""]
        R += ["", "## Caminhos", f"- Pasta: {posix(pasta)}", f"- Vídeo: {posix(video)}"]
        for f in lista_folhas:
            R.append(f"- Folha de contato: {posix(f)}")
        R += [f"- Quadros: {posix(qdir)}", f"- Quadros cheios: {posix(cdir)}"]
        if segs:
            R.append(f"- Transcrição: {posix(pasta / 'transcricao.md')}")
        R += ["", "## Linha do tempo", ""]
        R += [x[2] for x in linhas]
        R += ["", "## Contagens",
              f"- Cenas detectadas: {n_detectadas}",
              f"- Descartadas por dedup: {desc_dedup}",
              f"- Descartadas pelo teto ({teto}): {desc_teto}",
              f"- Quadros mantidos: {len(quadros)} ({origem})",
              f"- Quadros cheios: {len(cheios)}"]
        if avisos:
            R += ["", "## Avisos"] + [f"- {x}" for x in avisos]
        rel = pasta / "relatorio.md"
        rel.write_text("\n".join(R) + "\n", encoding="utf-8")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print(posix(rel))
    print(f"cenas={n_detectadas} dedup={desc_dedup} teto={desc_teto} quadros={len(quadros)} "
          f"cheios={len(cheios)} folhas={len(lista_folhas)} tempo={time.time() - t0:.0f}s")
    if a.desmontar:
        # mesmo fluxo: chama o desmontar.py na pasta que acabou de ser gerada, já com a música separada
        r = subprocess.run([sys.executable, str(Path(__file__).with_name("desmontar.py")), str(video), "--base", str(pasta), "--separar"])
        if r.returncode != 0:
            aviso("o desmontar falhou; o relatório de assistir continua valendo")


if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8")
        except Exception:
            pass
    main()
