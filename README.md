# Criador de AppImage de Tradução Steam

Aplicativo GTK 3 para preparar um instalador AppImage de uma tradução de jogo
Steam no Linux. O instalador Windows da tradução é executado em um ambiente
isolado com Proton (ou Wine como alternativa); o programa captura os arquivos
alterados na pasta do jogo e os empacota para instalação e restauração.

## Fluxo

1. Detecta jogos instalados pelos manifestos da Steam, incluindo bibliotecas
   adicionais, AppID, pasta de instalação, prefixo compatdata e Proton
   configurado.
2. Selecione o jogo e o arquivo `.exe` do instalador da tradução na interface.
3. Executa o instalador em um snapshot Bubblewrap/OverlayFS. O jogo, o prefixo
   original e a instalação do Proton não recebem as gravações do instalador.
4. Compara os arquivos gravados na camada do jogo e ignora executáveis e
   metadados comuns de instaladores Windows.
5. Gera um AppImage com as alterações detectadas e um gerenciador para instalar,
   reinstalar ou restaurar os arquivos originais.

O AppImage faz backup dos arquivos substituídos em
`_backup_linux_traducoes`, dentro da pasta do jogo. O ícone é obtido do cache da
Steam quando disponível; caso contrário, é criado um ícone PNG padrão.

## Compatibilidade e limites atuais

- O fluxo completo de captura e geração requer um jogo Steam com AppID e pasta
  de instalação detectáveis.
- Prefixos convencionais do Heroic, Lutris e Wine também podem aparecer na
  detecção, mas a execução isolada e a geração descritas aqui estão atualmente
  limitadas ao formato de jogo Steam/Proton.
- Apenas alterações na pasta do jogo são incluídas no pacote. Alterações feitas
  pelo instalador em outros locais do prefixo não são empacotadas.
- O instalador deve gravar a tradução na pasta do jogo. O sandbox não disponibiliza
  acesso à rede; instaladores que baixam arquivos durante a execução podem falhar.
- Um código de saída diferente de zero ou a ausência de arquivos alterados é
  reportado na interface; não significa que uma tradução válida foi produzida.

## Requisitos

- Linux com GTK 3, PyGObject e Python 3.9 ou superior.
- Steam para Linux com Proton configurado para o jogo, ou Wine disponível no
  `PATH` como alternativa.
- Bubblewrap (`bwrap`) e OverlayFS, para executar o instalador em um snapshot.
- `appimagetool`, para gerar o AppImage.
- Zenity ou KDialog é opcional; se nenhum estiver instalado, o gerenciador usa
  o terminal.

No Fedora, instale os componentes nativos da interface e do sandbox:

```bash
sudo dnf install python3 python3-gobject gtk3 bubblewrap zenity
```

Crie o ambiente virtual com acesso aos pacotes do sistema (PyGObject/GTK é
fornecido pelo Fedora) e instale as dependências Python:

```bash
python3 -m venv --system-site-packages .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

`requirements.txt` declara PyGObject, a dependência Python usada pela interface.
O GTK 3, Bubblewrap, Zenity/KDialog e `appimagetool` são componentes do sistema,
não pacotes Python; instale ou disponibilize `appimagetool` no `PATH`
separadamente. `wine` só é necessário quando o jogo não tem um Proton
selecionável.

### Fedora no WSL

O Fedora precisa estar instalado no WSL e a interface gráfica do WSLg ativa. A
Steam e o jogo precisam estar instalados dentro do Linux; uma instalação Steam
somente do Windows não fornece bibliotecas ou prefixos Proton utilizáveis pelo
aplicativo.

## Executar

Na pasta do projeto:

```bash
python3 main.py
```

Para listar os jogos detectados no terminal:

```bash
python3 main.py --list
```

Para executar os testes:

```bash
python3 -m unittest discover -s tests -v
```

## Logs

As execuções e saídas do Proton/Wine são registradas em
`logs/execucoes.log`. O arquivo é rotativo (até 5 MiB, com três cópias
anteriores). Caminhos locais e detalhes do ambiente podem aparecer nos logs;
revise-os antes de compartilhá-los.
