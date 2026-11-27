---
name: assistir-video
description: Use quando eu mandar um vídeo ou Reel de referência (link público do Instagram, YouTube ou arquivo) para estudar, analisar, entender o gancho, o ritmo, os cortes ou o texto na tela, ou quando eu pedir "desmonta", "como recriar" ou "faz igual do meu jeito". Baixa o vídeo, transcreve com tempos (Whisper local), tira quadros por corte de cena, monta folha de contato e relatório. Tudo roda no computador; só o download usa internet. Para só resumir ou tirar o texto de um vídeo, use ler-video. Responda sempre em português.
---

# Assistir vídeo

Irmã da ler-video, focada em estudar uma referência para recriar: quadro em cada corte de cena, relatório em linha do tempo e o modo desmontar.

Requisitos além dos da ler-video: `python -m pip install numpy pillow librosa`.

## Comando
python ~/.claude/skills/assistir-video/scripts/assistir.py <url ou arquivo> [opções]

- --saida PASTA: onde salvar (padrão: ./referencias). Cada vídeo ganha uma pasta.
- --inicio S --fim S: só um trecho.
- --momentos 4.5,12,30: quadros em resolução cheia nesses segundos.
- --sem-transcricao: pula a transcrição.
- --idioma pt: força o idioma.
- --desmontar: além do relatório, gera o desmonte para recriar.

## Como ler a saída
1. Abrir o relatorio.md: linha do tempo com fala, quadro de cada corte e quadros cheios.
2. Abrir a folha.jpg para ver o vídeo inteiro de relance.
3. Abrir em resolução cheia o que for decisão visual (gancho, texto na tela, números).

## Modo desmontar
Com --desmontar (ou scripts/desmontar.py <pasta já assistida>), sai em <pasta>/desmonte/:
- mapa.jpg: um quadro de cada plano, numerado.
- planos/: início, meio e fim de cada plano.
- desmonte.md: ritmo (plano médio, cortes por 10 s), BPM, picos de som e a fala de cada plano.

Depois do script, preencher no desmonte.md, olhando os quadros:
1. A origem de cada plano (filmado, grafismo, tela, foto, IA) e como refazer.
2. O plano de recriação: o que filmar, o que montar, o som.
3. O que é seu: levar a estrutura e trocar a pele (tema, voz, cor, marca). Nunca copiar texto, marca ou vinheta do original.

## Limites
- Instagram privado ou com login não funciona.
- Os picos de som são medidos no áudio misto e confundem começo de palavra com efeito: ouvir antes de afirmar.
- O BPM erra com voz por cima. Com o REA-Video instalado (variável REA_VIDEO_EXE) e --separar, ele mede só na música.
