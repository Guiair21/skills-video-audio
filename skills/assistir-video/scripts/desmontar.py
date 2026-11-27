"""Desmontar vídeo: planos, ritmo, batida e picos de som, para recriar.

Ideia roubada do REA-Video (github.com/JuneYaooo/rea-video) e refeita do nosso jeito:
o script mede o que número mede bem (cortes, BPM, batida, picos de som, fala por plano)
e entrega as folhas de cada plano para o Claude OLHAR e decidir a origem
(filmado, IA, grafismo, tela, foto). No teste de 07/11/2026 o REA-Video chamou de "IA"
um vídeo 100% filmado porque decidia por estatística de pixel. Aqui quem decide é o olho.

Uso:
  python desmontar.py <pasta do assistir-video | arquivo de vídeo> [--limiar 0.30]
Saída na própria pasta: desmonte/ (planos/*.jpg, mapa.jpg, desmonte.json, desmonte.md)
"""
import os
import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    if _s.encoding and _s.encoding.lower() != "utf-8":
        _s.reconfigure(encoding="utf-8")

TOL_BATIDA = 0.07      # corte a até 70 ms de uma batida conta como "na batida"
TOL_PICO = 0.08        # pico de som a até 80 ms de um corte conta como "som no corte"
MAX_PICOS = 25         # teto de picos de som listados como candidatos a efeito
PLANO_MIN = 0.25       # cortes mais próximos que isso viram um só (clarão, flash)
LARG = 300             # largura de cada quadro na folha do plano


def rodar(cmd):
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise SystemExit(f"Falhou: {' '.join(map(str, cmd[:4]))}...\n{r.stderr[-800:]}")
    return r


def duracao(video):
    r = rodar(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", video])
    return float(r.stdout.strip())


def fmt(t):
    return f"{int(t // 60):02d}:{t % 60:04.1f}"


SECO = 0.45  # força de cena a partir da qual é corte seco; abaixo pode ser animação dentro do mesmo grafismo
               # (teste 07/11: corte real 1.0; troca de letra numa vinheta 0.30-0.36)


def cortes(video, limiar):
    """Devolve [(tempo, força)]. Força é o scene score do ffmpeg (0 a 1)."""
    r = rodar(["ffmpeg", "-hide_banner", "-nostdin", "-i", video, "-an",
               "-vf", f"select='gt(scene,{limiar})',metadata=print", "-f", "null", "-"])
    ts = [float(x) for x in re.findall(r"pts_time:([0-9.]+)", r.stderr)]
    sc = [float(x) for x in re.findall(r"lavfi\.scene_score=([0-9.]+)", r.stderr)]
    limpos = []
    for t, s in zip(ts, sc):
        if limpos and t - limpos[-1][0] < PLANO_MIN:
            if s > limpos[-1][1]:
                limpos[-1] = (limpos[-1][0], s)  # junta e fica com a força maior
            continue
        limpos.append((t, s))
    return limpos


def quadro(video, t, destino):
    rodar(["ffmpeg", "-y", "-hide_banner", "-nostdin", "-ss", f"{max(t, 0):.3f}", "-i", video,
           "-frames:v", "1", "-an", "-vf", f"scale={LARG}:-2", "-q:v", "3", destino])


def fonte(tam):
    from PIL import ImageFont
    for nome in ("arial.ttf", "segoeui.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(nome, tam)
        except OSError:
            pass
    return ImageFont.load_default()


def folha(imagens, rotulos, destino, colunas):
    from PIL import Image, ImageDraw
    ims = [Image.open(p).convert("RGB") for p in imagens]
    w, h = ims[0].size
    linhas = (len(ims) + colunas - 1) // colunas
    out = Image.new("RGB", (w * colunas, h * linhas), "black")
    d = ImageDraw.Draw(out)
    f = fonte(18)
    for i, (im, rot) in enumerate(zip(ims, rotulos)):
        x, y = (i % colunas) * w, (i // colunas) * h
        out.paste(im.resize((w, h)), (x, y))
        d.rectangle([x, y, x + d.textlength(rot, font=f) + 10, y + 26], fill="black")
        d.text((x + 5, y + 3), rot, fill="white", font=f)
    out.save(destino, quality=88)


REA = Path(os.environ.get("REA_VIDEO_EXE", "rea-video"))  # opcional: separador de voz e música do REA-Video


def separar_musica(video, saida):
    """Separa voz e música com o separador do REA-Video (modelo UVR, local). Devolve music.wav ou None."""
    musica = saida / "stems" / "music.wav"
    # reaproveita só se for mais nova que o vídeo (senão é de outro vídeo e refaz)
    if musica.exists() and musica.stat().st_mtime >= Path(video).stat().st_mtime:
        return musica
    if not REA.exists():
        return None
    import os
    env = dict(os.environ, PYTHONUTF8="1")
    # o REA-Video grava em <-o>/stems/, por isso -o é a própria pasta de saída
    r = subprocess.run([str(REA), "stems", str(video), "-o", str(saida)], capture_output=True, env=env)
    return musica if r.returncode == 0 and musica.exists() else None


def audio(video, tmp, musica=None):
    try:
        import librosa
        import numpy as np
    except ImportError:
        return None, "librosa não instalada: sem BPM e sem picos de som"
    wav = Path(tmp) / "a.wav"
    r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(video), "-vn", "-ac", "1", "-ar", "22050", str(wav)],
                       capture_output=True)
    if r.returncode != 0 or not wav.exists():
        return None, "vídeo sem áudio"
    y, sr = librosa.load(str(wav), sr=22050)
    # batida: na faixa só de música quando houver; com voz por cima o BPM erra (teste 07/11: 83 no misto, 136 na música)
    ym = librosa.load(str(musica), sr=22050)[0] if musica else y
    tempo, beats = librosa.beat.beat_track(y=ym, sr=sr)
    batidas = librosa.frames_to_time(beats, sr=sr).tolist()
    env = librosa.onset.onset_strength(y=y, sr=sr)
    ons = librosa.onset.onset_detect(onset_envelope=env, sr=sr)
    if len(ons):
        forca = env[ons]
        # candidatos a efeito sonoro: no máximo 1 pico a cada 0,5 s e só os MAX_PICOS mais fortes
        cand = sorted(zip(forca.tolist(), librosa.frames_to_time(ons, sr=sr).tolist()), reverse=True)
        escolhidos = []
        for s, t in cand:
            if all(abs(t - x) >= 0.5 for x in escolhidos):
                escolhidos.append(t)
            if len(escolhidos) >= MAX_PICOS:
                break
        picos = sorted(round(t, 2) for t in escolhidos)
    else:
        picos = []
    bpm = float(np.atleast_1d(tempo)[0])
    fonte_bpm = "faixa de música separada" if musica else "áudio misto (pouco confiável se tiver voz; use --separar)"
    return {"bpm": round(bpm, 1), "bpm_fonte": fonte_bpm,
            "batidas": [round(b, 3) for b in batidas], "picos": picos}, None


def perto(t, lista, tol):
    return any(abs(t - x) <= tol for x in lista)


def fala_no_plano(segs, ini, fim):
    pal = [w["palavra"] for s in segs for w in s.get("palavras", []) if ini <= w["inicio"] < fim]
    return " ".join(pal).strip()


def main():
    ap = argparse.ArgumentParser(description="Desmonta um vídeo em planos, ritmo e som para recriar.")
    ap.add_argument("alvo", help="pasta do assistir-video (com video.mp4) ou arquivo de vídeo")
    ap.add_argument("--limiar", type=float, default=0.30, help="sensibilidade do corte (menor = mais cortes)")
    ap.add_argument("--separar", action="store_true",
                    help="separa voz e música (separador do REA-Video, opcional; caminho na variável REA_VIDEO_EXE) para o BPM sair certo")
    ap.add_argument("--base", help="pasta onde gravar desmonte/ e procurar transcricao.json (usado pelo assistir.py)")
    a = ap.parse_args()

    alvo = Path(a.alvo)
    video = alvo / "video.mp4" if alvo.is_dir() else alvo
    base = Path(a.base) if a.base else (alvo if alvo.is_dir() else alvo.parent)
    if not video.exists():
        raise SystemExit(f"Não achei o vídeo: {video}")
    saida = base / "desmonte"
    (saida / "planos").mkdir(parents=True, exist_ok=True)

    segs = []
    tj = base / "transcricao.json"
    if tj.exists():
        segs = json.loads(tj.read_text(encoding="utf-8")).get("segmentos", [])

    dur = duracao(video)
    # corte a menos de PLANO_MIN do começo ou do fim é sobra de transição, não plano
    cf = [(t, s) for t, s in cortes(video, a.limiar) if PLANO_MIN <= t <= dur - PLANO_MIN]
    cs = [t for t, _ in cf]
    forca = dict(cf)
    secos = [t for t, s in cf if s >= SECO]
    bordas = [0.0] + cs + [dur]
    planos = []
    with tempfile.TemporaryDirectory() as tmp:
        meios = []
        for i, (ini, fim) in enumerate(zip(bordas, bordas[1:]), 1):
            pid = f"plano_{i:03d}"
            ts = [ini + 0.05, (ini + fim) / 2, max(fim - 0.08, ini + 0.05)]
            arqs = []
            for k, t in enumerate(ts):
                p = Path(tmp) / f"{pid}_{k}.jpg"
                quadro(video, t, p)
                arqs.append(p)
            folha(arqs, [f"{pid} início {fmt(ts[0])}", f"meio {fmt(ts[1])}", f"fim {fmt(ts[2])}"],
                  saida / "planos" / f"{pid}.jpg", 3)
            meios.append(arqs[1])
            planos.append({"id": pid, "inicio": round(ini, 2), "fim": round(fim, 2),
                           "duracao": round(fim - ini, 2), "fala": fala_no_plano(segs, ini, fim),
                           "folha": f"planos/{pid}.jpg",
                           "entrada": "início" if ini == 0 else (
                               f"corte seco ({forca[ini]:.2f})" if forca[ini] >= SECO
                               else f"mudança suave ({forca[ini]:.2f}): animação no mesmo plano ou transição com fusão/desfoque; olhar a folha"),
                           # a preencher pelo Claude depois de olhar a folha:
                           "origem": "", "evidencia": "", "como_refazer": ""})
        folha(meios, [f"{i} {fmt(p['inicio'])}" for i, p in enumerate(planos, 1)], saida / "mapa.jpg", 6)
        musica = separar_musica(video, saida) if a.separar else None
        if a.separar and not musica:
            print("aviso: não consegui separar a música (REA-Video ausente ou falhou); BPM no áudio misto")
        som, aviso_som = audio(video, tmp, musica)

    # ritmo medido só pelos cortes secos: troca de letra numa vinheta não é plano novo
    bs = [0.0] + secos + [dur]
    durs = sorted(b - a_ for a_, b in zip(bs, bs[1:]))
    ritmo = {"planos": len(durs), "mudancas_suaves": len(cs) - len(secos), "duracao_total": round(dur, 2),
             "plano_medio": round(sum(durs) / len(durs), 2),
             "plano_mediano": round((durs[(len(durs) - 1) // 2] + durs[len(durs) // 2]) / 2, 2),
             "cortes_por_10s": round(len(secos) / dur * 10, 1),
             "cortes_nos_3s": sum(1 for t in secos if t < 3)}
    if som:
        nb = sum(1 for t in cs if perto(t, som["batidas"], TOL_BATIDA))
        ns = sum(1 for t in cs if perto(t, som["picos"], TOL_PICO))
        ritmo.update(bpm=som["bpm"], bpm_fonte=som["bpm_fonte"],
                     cortes_e_mudancas_na_batida=f"{nb}/{len(cs)}",
                     cortes_e_mudancas_com_pico_de_som=f"{ns}/{len(cs)}", picos_de_som=len(som["picos"]))

    if som and not musica and not aviso_som:
        aviso_som = "BPM medido no áudio misto; com voz por cima ele erra. Rode com --separar."
    dados = {"video": str(video), "ritmo": ritmo, "aviso_som": aviso_som, "planos": planos,
             "som": som, "regra": "origem decidida olhando a folha, nunca por estatística de pixel"}
    (saida / "desmonte.json").write_text(json.dumps(dados, ensure_ascii=False, indent=1), encoding="utf-8")

    md = ["# Desmonte", "", f"Vídeo: `{video}`", "", "## Ritmo e som", ""]
    md += [f"- {k.replace('_', ' ')}: {v}" for k, v in ritmo.items()]
    if aviso_som:
        md.append(f"- aviso: {aviso_som}")
    if som and som["picos"]:
        lista = ", ".join(fmt(t) for t in som["picos"])
        md.append(f"- picos de som fortes (candidatos a efeito): {lista}")
    md += ["", "## Planos", "", "Origem: filmado · IA · grafismo · tela · foto parada · trecho de filme. Preencher olhando a folha.", "",
           "Ritmo acima conta só cortes secos. Mudança suave (animação ou transição com fusão) entra na tabela para eu olhar e decidir; se for transição, somar no ritmo à mão.", "",
           "| # | tempo | dur | entrada | fala | origem | evidência | como refazer |", "|---|---|---|---|---|---|---|---|"]
    for i, p in enumerate(planos, 1):
        md.append(f"| {i} | {fmt(p['inicio'])}–{fmt(p['fim'])} | {p['duracao']}s | {p['entrada']} | {p['fala'][:60]} |  |  |  |")
    md += ["", "## Plano de recriação", "", "### Filmar", "", "### Gerar com IA", "",
           "### Montar no editor ou em código", "", "### Som", "", "### O que é nosso (o roubo de artista)", ""]
    (saida / "desmonte.md").write_text("\n".join(md), encoding="utf-8")

    print(saida / "desmonte.md")
    if som and not musica:  # repetido no terminal de propósito
        print("aviso: BPM medido no áudio misto; com voz por cima ele erra. Rode com --separar.")
    print(f"trechos={len(planos)} " + " ".join(f"{k}={v}" for k, v in ritmo.items()))


if __name__ == "__main__":
    main()
