# Relatório

`relatorio.md` é a fonte do relatório em PDF. Antes de gerar o PDF:

1. Procure por **[PREENCHER]** e complete: nomes da equipe, resultados reais do Wireshark e do Ollama, evidências do
   checklist da demonstração.
2. Coloque as capturas de tela e os `.pcapng` em `docs/captures/` (nomes esperados em `docs/wireshark.md`) e, se quiser,
   incorpore as imagens com `![legenda](../captures/arquivo.png)`.
3. Gere o PDF por um destes caminhos:
   - `pandoc relatorio.md -o relatorio.pdf` (requer o pandoc e um motor LaTeX);
   - abrir o `relatorio.md` no VS Code com a extensão *Markdown PDF* e exportar;
   - colar o conteúdo em um editor de texto (Word, Google Docs) e exportar como PDF.
