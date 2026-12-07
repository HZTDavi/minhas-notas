#!/usr/bin/env python3
"""Minhas Notas - servidor local.

Serve a interface, guarda as notas em dados.json e dispara os lembretes
como notificação do sistema (funciona mesmo com o navegador fechado).
Opcional por lembrete: tocar som no PC e vibrar o celular (via app ntfy).
"""
import json
import os
import sys
import shutil
import subprocess
import threading
import time
import urllib.request
import zipfile
import io
from datetime import datetime
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

PASTA = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(PASTA, "web")
DADOS = os.path.join(PASTA, "dados.json")
NOTIFICADOS = os.path.join(PASTA, "notificados.json")
CONFIG = os.path.join(PASTA, "config.json")
CONEXAO = os.path.join(PASTA, "conexao.json")   # código da conexão entre aparelhos (o app manda) + "ver tela" ligado?
HOST, PORTA = "127.0.0.1", 8765
SONS = "/usr/share/sounds/freedesktop/stereo"
SONS_DISPONIVEIS = {
    "alarme": "alarm-clock-elapsed.oga",
    "sino": "bell.oga",
    "telefone": "phone-incoming-call.oga",
    "mensagem": "message-new-instant.oga",
    "concluido": "complete.oga",
}
WINDOWS = os.name == "nt"
# Windows: sons nativos das notificações (o alarme fica tocando até clicar em "Parar alarme")
SONS_WINDOWS = {
    "alarme": "ms-winsoundevent:Notification.Looping.Alarm",
    "sino": "ms-winsoundevent:Notification.Looping.Alarm2",
    "telefone": "ms-winsoundevent:Notification.Looping.Call",
    "mensagem": "ms-winsoundevent:Notification.Looping.Alarm5",
    "concluido": "ms-winsoundevent:Notification.Looping.Alarm4",
}
SONS_WINDOWS_TESTE = {"alarme": "SystemExclamation", "sino": "SystemAsterisk", "telefone": "SystemHand",
                      "mensagem": "SystemNotification", "concluido": "SystemDefault"}
# ID do PowerShell: o Windows aceita mostrar notificação com ele sem registrar o app
APP_ID_WINDOWS = "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe"
SCRIPT_TOAST = r"""
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
function Esc([string]$t) { [System.Security.SecurityElement]::Escape($t) }
$titulo = Esc $env:MN_TITULO; $texto = Esc $env:MN_TEXTO
if ($env:MN_SOM) {
  $xml = "<toast scenario='alarm' duration='long'><visual><binding template='ToastGeneric'><text>$titulo</text><text>$texto</text></binding></visual>" +
         "<audio src='$($env:MN_SOM)' loop='true'/><actions><action activationType='system' arguments='dismiss' content='Parar alarme'/></actions></toast>"
} else {
  $xml = "<toast><visual><binding template='ToastGeneric'><text>$titulo</text><text>$texto</text></binding></visual></toast>"
}
$doc = New-Object Windows.Data.Xml.Dom.XmlDocument; $doc.LoadXml($xml)
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($env:MN_APP).Show([Windows.UI.Notifications.ToastNotification]::new($doc))
"""


def notificar_windows(titulo, texto, com_som):
    env = {**os.environ, "MN_TITULO": titulo, "MN_TEXTO": texto, "MN_APP": APP_ID_WINDOWS,
           "MN_SOM": SONS_WINDOWS.get(config()["som"], SONS_WINDOWS["alarme"]) if com_som else ""}
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", SCRIPT_TOAST],
                           env=env, timeout=20, check=False, capture_output=True, text=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception as e:  # noqa: BLE001
        print("Falha ao notificar:", e, flush=True)
        return False
    if r.returncode != 0:
        print("Falha ao notificar:", r.stderr.strip(), flush=True)
    return r.returncode == 0


CONFIG_PADRAO = {"som": "alarme", "duracao_max": 60, "ntfy_servidor": "https://ntfy.sh", "ntfy_topico": ""}

trava = threading.Lock()

# ---------- atualização automática ----------
SITE = "https://minhas-notas-22fae.web.app"
# só estes arquivos do programa são trocados; as notas (dados.json, config.json, notificados.json) nunca
PROGRAMA = {"servidor.py", "bolha.py", "abrir.sh", "reiniciar-bolha.sh", "instalar.sh", "icone.svg",
            "abrir.vbs", "iniciar-servidor.vbs", "minhas-notas.ico", "desinstalar.bat"}


def atualizar_programa():
    """Baixa o pacote novo do site e troca os arquivos do programa. Devolve (ok, mensagem)."""
    if os.path.isdir(os.path.join(PASTA, ".git")):
        return False, "Este PC usa a pasta de desenvolvimento (git): atualize pelo git."
    nome = "MinhasNotas-Windows.zip" if WINDOWS else "MinhasNotas-Linux.zip"
    try:
        with urllib.request.urlopen(f"{SITE}/{nome}?t={int(time.time())}", timeout=60) as r:
            pacote = zipfile.ZipFile(io.BytesIO(r.read()))
    except Exception as e:  # noqa: BLE001
        return False, f"Não consegui baixar a atualização ({e})."
    novos_web = {}
    for info in pacote.infolist():
        if info.is_dir():
            continue
        partes = info.filename.split("/", 1)
        rel = partes[1] if len(partes) == 2 else partes[0]   # tira a pasta raiz do zip
        if rel.startswith("web/"):
            novos_web[rel[4:]] = pacote.read(info)
        elif rel in PROGRAMA:
            destino = os.path.join(PASTA, rel)
            tmp = destino + ".novo"
            with open(tmp, "wb") as f:
                f.write(pacote.read(info))
            if not WINDOWS and rel.endswith((".sh", ".py")):
                os.chmod(tmp, 0o755)
            os.replace(tmp, destino)
    if novos_web:   # troca a pasta web inteira de uma vez
        nova, velha = WEB + ".novo", WEB + ".velha"
        shutil.rmtree(nova, ignore_errors=True)
        for rel, conteudo in novos_web.items():
            caminho = os.path.join(nova, *rel.split("/"))
            os.makedirs(os.path.dirname(caminho), exist_ok=True)
            with open(caminho, "wb") as f:
                f.write(conteudo)
        shutil.rmtree(velha, ignore_errors=True)
        if os.path.isdir(WEB):
            os.replace(WEB, velha)
        os.replace(nova, WEB)
        shutil.rmtree(velha, ignore_errors=True)
    return True, "Atualizado"


def reiniciar_depois():
    """Reinicia o servidor (e a bolinha no Linux) com o código novo, logo depois de responder."""
    def _vai():
        time.sleep(1.0)
        if not WINDOWS and os.path.exists(os.path.join(PASTA, "reiniciar-bolha.sh")):
            subprocess.Popen(["bash", os.path.join(PASTA, "reiniciar-bolha.sh")], start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os.execv(sys.executable, [sys.executable, os.path.join(PASTA, "servidor.py")])
    threading.Thread(target=_vai, daemon=True).start()


def ler_json(caminho, padrao):
    try:
        with open(caminho, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return padrao


def gravar_json(caminho, dados):
    tmp = caminho + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(dados, f, ensure_ascii=False, indent=1)
    os.replace(tmp, caminho)


def config():
    return {**CONFIG_PADRAO, **ler_json(CONFIG, {})}


def _tocador():
    return shutil.which("pw-play") or shutil.which("paplay")


def _arquivo_som(nome=None):
    nome = nome or config()["som"]
    return os.path.join(SONS, SONS_DISPONIVEIS.get(nome, SONS_DISPONIVEIS["alarme"]))


def notificar(titulo, texto, com_som=False):
    """Mostra a notificação. Com som, o alarme toca em loop até a
    notificação ser fechada (ou clicada em "Parar alarme"), com limite de tempo."""
    titulo = titulo or "Lembrete"
    texto = texto or ""
    if WINDOWS:
        return notificar_windows(titulo, texto, com_som)
    if not shutil.which("notify-send"):
        cmd = ["gdbus", "call", "--session",
               "--dest", "org.freedesktop.Notifications",
               "--object-path", "/org/freedesktop/Notifications",
               "--method", "org.freedesktop.Notifications.Notify",
               "Minhas Notas", "0", "appointment-soon", titulo, texto,
               "[]", "{'urgency': <byte 2>}", "-1"]
        try:
            r = subprocess.run(cmd, timeout=10, check=False, capture_output=True, text=True)
        except Exception as e:  # noqa: BLE001
            print("Falha ao notificar:", e, flush=True)
            return False
        if r.returncode == 0 and com_som:
            tocar_som(vezes=2)
        return r.returncode == 0

    cmd = ["notify-send", "-a", "Minhas Notas", "-u", "critical", "-i", "appointment-soon", "-p"]
    if com_som:
        cmd += ["-A", "parar=Parar alarme"]
    cmd += [titulo, texto]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        primeira = proc.stdout.readline().strip()  # ID da notificação = apareceu
    except Exception as e:  # noqa: BLE001
        print("Falha ao notificar:", e, flush=True)
        return False
    if not primeira.isdigit():
        proc.wait(timeout=10)
        print("Falha ao notificar:", proc.stderr.read().strip(), flush=True)
        return False
    print(f"Notificação {primeira} exibida" + (" com alarme" if com_som else ""), flush=True)
    if com_som:
        parar = threading.Event()
        tocar_alarme(parar)

        def _esperar_fechar():
            try:
                proc.wait(timeout=max(5, int(config()["duracao_max"])) + 5)
            except subprocess.TimeoutExpired:
                proc.kill()
            parar.set()
            print(f"Notificação {primeira} fechada — alarme parado", flush=True)
        threading.Thread(target=_esperar_fechar, daemon=True).start()
    return True


def tocar_alarme(parar):
    """Toca o som em loop até `parar` ser acionado ou acabar o tempo máximo."""
    tocador, arquivo = _tocador(), _arquivo_som()
    if not tocador or not os.path.exists(arquivo):
        print("Sem tocador de som ou arquivo:", arquivo, flush=True)
        return
    limite = time.monotonic() + max(5, int(config()["duracao_max"]))

    def _loop():
        while not parar.is_set() and time.monotonic() < limite:
            som = subprocess.Popen([tocador, arquivo], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            while som.poll() is None:
                if parar.wait(0.1) or time.monotonic() >= limite:
                    som.terminate()
                    som.wait()
                    break
            parar.wait(0.4)  # pequena pausa entre os toques
    threading.Thread(target=_loop, daemon=True).start()


def tocar_som(nome=None, vezes=1):
    """Toca o som algumas vezes (usado no botão "Ouvir")."""
    if WINDOWS:
        import winsound
        alias = SONS_WINDOWS_TESTE.get(nome or config()["som"], "SystemExclamation")
        threading.Thread(target=lambda: [winsound.PlaySound(alias, winsound.SND_ALIAS) for _ in range(vezes)], daemon=True).start()
        return
    tocador, arquivo = _tocador(), _arquivo_som(nome)
    if not tocador or not os.path.exists(arquivo):
        return

    def _tocar():
        for _ in range(vezes):
            subprocess.run([tocador, arquivo], timeout=30, check=False, capture_output=True)
    threading.Thread(target=_tocar, daemon=True).start()


def enviar_celular(titulo, texto):
    """Envia para o app ntfy no celular, com prioridade máxima (vibra forte)."""
    cfg = config()
    topico = (cfg.get("ntfy_topico") or "").strip()
    if not topico:
        return False
    corpo = json.dumps({
        "topic": topico,
        "title": titulo or "Lembrete",
        "message": texto or "⏰",
        "priority": 5,
        "tags": ["alarm_clock"],
    }).encode("utf-8")
    req = urllib.request.Request(cfg["ntfy_servidor"].rstrip("/"), data=corpo, method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "minhas-notas"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return 200 <= r.status < 300
    except Exception as e:  # noqa: BLE001
        print("Falha ao enviar ao celular:", e, flush=True)
        return False


def resumo(nota):
    if nota.get("tipo") == "lista":
        itens = [i.get("texto", "") for i in nota.get("itens", []) if not i.get("feito")]
        return "\n".join("• " + t for t in itens[:6])
    return (nota.get("texto") or "")[:200]


def verificar_lembretes():
    while True:
        try:
            with trava:
                notas = ler_json(DADOS, {"notas": []}).get("notas", [])
                enviados = set(ler_json(NOTIFICADOS, []))
            agora = datetime.now()
            ok = []
            # Monta a lista de lembretes: da nota inteira e de itens específicos
            lembretes = []
            for n in notas:
                if n.get("lixeira"):
                    continue
                if n.get("lembrete"):
                    lembretes.append((f"{n.get('id')}|{n['lembrete']}", n["lembrete"], n.get("alerta"),
                                      "⏰ " + (n.get("titulo") or "Lembrete"), resumo(n)))
                if n.get("tipo") == "lista":
                    for i in n.get("itens", []):
                        if i.get("lembrete") and not i.get("feito"):
                            lembretes.append((f"{n.get('id')}:{i.get('id')}|{i['lembrete']}", i["lembrete"], i.get("alerta"),
                                              "⏰ " + (i.get("texto") or "Item da lista"),
                                              "Da lista: " + (n.get("titulo") or "sem título")))
            for chave, quando, alerta, titulo, corpo in lembretes:
                try:
                    if datetime.fromisoformat(quando) > agora:
                        continue
                except ValueError:
                    continue
                alerta = {"som": True, "celular": False, **(alerta or {})}
                # PC: só marca como enviado se a notificação realmente apareceu;
                # se falhar (ex.: logo após ligar o PC), tenta de novo na próxima volta.
                if chave not in enviados and notificar(titulo, corpo, com_som=alerta["som"]):
                    ok.append(chave)
                # Celular: controle separado, para não reenviar se só o PC falhou
                if alerta["celular"] and chave + "|cel" not in enviados:
                    if enviar_celular(titulo, corpo):
                        ok.append(chave + "|cel")
            if ok:
                with trava:
                    gravar_json(NOTIFICADOS, sorted(set(ler_json(NOTIFICADOS, [])) | set(ok)))
        except Exception as e:  # noqa: BLE001
            print("Erro nos lembretes:", e, flush=True)
        time.sleep(20)


# ---------- ver a tela deste PC de outro aparelho ----------
# O app (nuvem.js) manda para cá o código da conexão. Outro aparelho grava um pedido em
# espacos/<código>/pedidos/<meuId>; este PC tira o print e grava em espacos/<código>/telas/<meuId>.
# Só funciona se "Permitir ver a tela deste PC" estiver ligado (desligado por padrão).
SCRIPT_PRINT = r"""
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
Add-Type -Namespace MN -Name Dpi -MemberDefinition '[DllImport("user32.dll")] public static extern bool SetProcessDPIAware();'
[MN.Dpi]::SetProcessDPIAware() | Out-Null
$v = [System.Windows.Forms.SystemInformation]::VirtualScreen
$bmp = New-Object System.Drawing.Bitmap $v.Width, $v.Height
$g = [System.Drawing.Graphics]::FromImage($bmp); $g.CopyFromScreen($v.Left, $v.Top, 0, 0, $bmp.Size); $g.Dispose()
$esc = [Math]::Min(1.0, 2560 / $v.Width); $w = [int]($v.Width * $esc); $h = [int]($v.Height * $esc)
$out = New-Object System.Drawing.Bitmap $w, $h
$g2 = [System.Drawing.Graphics]::FromImage($out); $g2.InterpolationMode = 'HighQualityBicubic'; $g2.DrawImage($bmp, 0, 0, $w, $h); $g2.Dispose(); $bmp.Dispose()
$codec = [System.Drawing.Imaging.ImageCodecInfo]::GetImageEncoders() | Where-Object { $_.MimeType -eq 'image/jpeg' }
$p = New-Object System.Drawing.Imaging.EncoderParameters 1
$p.Param[0] = New-Object System.Drawing.Imaging.EncoderParameter ([System.Drawing.Imaging.Encoder]::Quality), ([long]70)
$ms = New-Object System.IO.MemoryStream; $out.Save($ms, $codec, $p); $out.Dispose()
[Console]::Out.Write("$w $h " + [Convert]::ToBase64String($ms.ToArray()))
"""


def conexao():
    return {"databaseURL": "", "codigo": "", "meuId": "", "nome": "", "permitir_tela": False, **ler_json(CONEXAO, {})}


def tirar_print():
    """Devolve (mime, base64, largura, altura) ou None."""
    if WINDOWS:
        try:
            r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", SCRIPT_PRINT],
                               timeout=40, check=False, capture_output=True, text=True,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            w, h, b64 = r.stdout.strip().split(" ", 2)
            return "image/jpeg", b64, int(w), int(h)
        except Exception as e:  # noqa: BLE001
            print("Falha no print:", e, flush=True)
            return None
    # Linux: tenta as ferramentas comuns (no Wayland algumas são bloqueadas)
    import base64
    import tempfile
    arq = os.path.join(tempfile.gettempdir(), "minhas-notas-tela.png")
    for cmd in (["grim", arq], ["gnome-screenshot", "-f", arq], ["spectacle", "-b", "-n", "-o", arq],
                ["scrot", "-o", arq], ["import", "-window", "root", arq]):
        if not shutil.which(cmd[0]):
            continue
        try:
            if os.path.exists(arq):
                os.remove(arq)
            subprocess.run(cmd, timeout=20, check=False, capture_output=True)
            if os.path.exists(arq) and os.path.getsize(arq) > 0:
                with open(arq, "rb") as f:
                    return "image/png", base64.b64encode(f.read()).decode("ascii"), 0, 0
        except Exception:  # noqa: BLE001
            continue
    return None


def nuvem(cx, caminho, metodo="GET", corpo=None):
    url = f"{cx['databaseURL'].rstrip('/')}/espacos/{cx['codigo']}/{caminho}.json"
    dados = None if corpo is None else json.dumps(corpo).encode("utf-8")
    req = urllib.request.Request(url, data=dados, method=metodo,
                                 headers={"Content-Type": "application/json", "User-Agent": "minhas-notas"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8") or "null")


def vigiar_pedidos_de_tela():
    while True:
        cx = conexao()
        try:
            if cx["codigo"] and cx["meuId"] and cx["databaseURL"]:
                pedido = nuvem(cx, f"pedidos/{cx['meuId']}")
                if isinstance(pedido, dict) and pedido.get("quando"):
                    nuvem(cx, f"pedidos/{cx['meuId']}", "DELETE")
                    resposta = {"pedido": pedido["quando"], "quando": {".sv": "timestamp"}}
                    foto = tirar_print() if cx["permitir_tela"] else None
                    if not cx["permitir_tela"]:
                        resposta["erro"] = "desligado"
                    elif not foto:
                        resposta["erro"] = "falhou"
                    else:
                        resposta.update(mime=foto[0], img=foto[1], w=foto[2], h=foto[3])
                    nuvem(cx, f"telas/{cx['meuId']}", "PUT", resposta)
                    if foto:
                        quem = str(pedido.get("nome") or "outro aparelho")[:40]
                        print(f"Print da tela enviado para {quem}", flush=True)
                        threading.Thread(target=notificar, args=("🖥 Print da tela enviado", f"Para: {quem}"),
                                         daemon=True).start()
        except Exception as e:  # noqa: BLE001
            print("Erro ao vigiar pedidos de tela:", e, flush=True)
        time.sleep(4)


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=WEB, **kw)

    def log_message(self, *a):
        pass

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def _json(self, codigo, obj):
        corpo = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(codigo)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(corpo)))
        self.end_headers()
        self.wfile.write(corpo)

    def _origem_ok(self):
        origem = self.headers.get("Origin")
        return not origem or origem in (f"http://{HOST}:{PORTA}", f"http://localhost:{PORTA}")

    def _corpo(self):
        tamanho = int(self.headers.get("Content-Length", 0))
        return json.loads(self.rfile.read(tamanho).decode("utf-8") or "{}")

    def do_GET(self):
        if self.path.startswith("/api/notas"):
            with trava:
                dados = ler_json(DADOS, {"notas": [], "marcadores": []})
                dados["notificados"] = ler_json(NOTIFICADOS, [])
            return self._json(200, dados)
        if self.path.startswith("/api/config"):
            return self._json(200, {**config(), "sons": list(SONS_DISPONIVEIS)})
        if self.path.startswith("/api/conexao"):
            return self._json(200, {"permitir_tela": conexao()["permitir_tela"], "suporta_tela": True})
        return super().do_GET()

    def do_PUT(self):
        if not self._origem_ok():
            return self._json(403, {"erro": "origem não permitida"})
        if self.path.startswith("/api/notas"):
            try:
                dados = self._corpo()
                assert isinstance(dados.get("notas"), list)
            except Exception:  # noqa: BLE001
                return self._json(400, {"erro": "dados inválidos"})
            with trava:
                gravar_json(DADOS, {"notas": dados["notas"],
                                    "marcadores": dados.get("marcadores", [])})
            return self._json(200, {"ok": True})
        if self.path.startswith("/api/config"):
            try:
                novo = self._corpo()
            except Exception:  # noqa: BLE001
                return self._json(400, {"erro": "dados inválidos"})
            cfg = config()
            for k in CONFIG_PADRAO:
                if k in novo:
                    cfg[k] = novo[k]
            with trava:
                gravar_json(CONFIG, cfg)
            return self._json(200, {"ok": True})
        if self.path.startswith("/api/conexao"):
            try:
                novo = self._corpo()
            except Exception:  # noqa: BLE001
                return self._json(400, {"erro": "dados inválidos"})
            cx = conexao()
            for k in ("databaseURL", "codigo", "meuId", "nome", "permitir_tela"):
                if k in novo:
                    cx[k] = novo[k]
            if not str(cx["databaseURL"]).startswith("https://"):
                cx["databaseURL"] = ""
            with trava:
                gravar_json(CONEXAO, cx)
            return self._json(200, {"ok": True, "permitir_tela": cx["permitir_tela"]})
        return self._json(404, {"erro": "não encontrado"})

    def do_POST(self):
        if not self._origem_ok():
            return self._json(403, {"erro": "origem não permitida"})
        if self.path.startswith("/api/testar-notificacao"):
            ok = notificar("⏰ Teste de alarme", "Feche esta notificação (ou clique em Parar alarme) e o som para.", com_som=True)
            return self._json(200, {"ok": ok})
        if self.path.startswith("/api/testar-som"):
            try:
                nome = self._corpo().get("som")
            except Exception:  # noqa: BLE001
                nome = None
            tocar_som(nome)
            return self._json(200, {"ok": True})
        if self.path.startswith("/api/atualizar"):
            ok, msg = atualizar_programa()
            if ok:
                reiniciar_depois()
            return self._json(200, {"ok": ok, "mensagem": msg})
        if self.path.startswith("/api/testar-celular"):
            ok = enviar_celular("⏰ Minhas Notas", "Teste: se o celular vibrou, está tudo certo! 📱")
            return self._json(200, {"ok": ok})
        return self._json(404, {"erro": "não encontrado"})


if __name__ == "__main__":
    threading.Thread(target=verificar_lembretes, daemon=True).start()
    threading.Thread(target=vigiar_pedidos_de_tela, daemon=True).start()
    print(f"Minhas Notas rodando em http://{HOST}:{PORTA}", flush=True)
    for tentativa in range(40):   # depois de uma atualização, a porta pode demorar um instante para soltar
        try:
            servidor = ThreadingHTTPServer((HOST, PORTA), Handler)
            break
        except OSError:
            time.sleep(0.5)
    else:
        raise SystemExit("Porta 8765 ocupada")
    servidor.serve_forever()
