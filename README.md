# Discipline Digest

Collect articles, reports and learning standards for any discipline, have them summarized by AI models, and write briefs
that cite their sources. It is made for teachers and writers who want a growing store of current material to draw on.

You send the app links, PDFs or text. Up to three models each read a source and write a draft summary, and a primary model
combines the drafts into one entry. Entries are sorted by topic, can be searched and filtered, and can be combined into a
brief with an executive summary, saved as a Word file and a web page.

The app runs on your own computer, in your browser. The models run through [Ollama](https://ollama.com). Collections are kept
in a folder that you choose, which can be a shared Google Drive folder.

> **AI can be wrong.** Check statements against their sources before you use them. The app shows the supporting passage for
> each key fact and marks passages it could not find in the source, but it cannot catch every mistake.

## Where it runs

| System | Status |
|---|---|
| macOS | Used and tested |
| Windows 11 | Written to work, not tested yet |
| Linux | Written to work, not tested yet |

## Install

You need:

- **Conda**, such as [Miniforge](https://conda-forge.org/download/) or Anaconda
- **[Ollama](https://ollama.com/download)**
- **[Git](https://git-scm.com/downloads)**, or choose **Code > Download ZIP** on GitHub instead of the first command below
- **[Google Drive for desktop](https://www.google.com/drive/download/)**, only if you want to share a collection (macOS and
  Windows)

In a terminal (on Windows, the Miniforge or Anaconda Prompt):

```
git clone https://github.com/dabulseco/discipline-digest.git
cd discipline-digest
conda env create -f environment.yml
conda activate cybernews
```

The environment is called `cybernews`, after the subject that the app was first made for.

## Get some models

The app offers the models that are installed in Ollama. Three different ones for the drafts work best, but one is enough. The
primary model can be one of the three.

- **Cloud models** run on Ollama's servers. They are quick and need no powerful computer, but **the text of your sources leaves
  your computer**, and you need an Ollama account. For example:

  ```
  ollama signin
  ollama pull gemma4:31b-cloud
  ollama pull gpt-oss:120b-cloud
  ```

- **Local models** run on your computer, so the text stays there. They need more memory and are slower. Choose from the
  [Ollama library](https://ollama.com/library) and install one with `ollama pull` and its name.

## Start the app

With Ollama running:

```
conda activate cybernews
streamlit run streamlit_app.py
```

Run this in the `discipline-digest` folder. The app opens in your browser. To stop it, press Ctrl+C in the terminal.

## Set it up the first time

Everything is on the **Settings** page.

1. **Shared folder:** enter the full path of an empty folder, or of a folder that already holds a collection, and choose **Use
   this folder**. The folder must exist already.
2. **Models:** choose one to three draft models and a primary model, and choose **Save models**. An embedding model is
   optional. It lets you search by meaning as well as by words.

An empty folder chosen here becomes a **Cybersecurity** collection. If you want a different subject, set this one up first and
then add your own as described below. You can remove Cybersecurity from the list afterwards.

## Add a discipline

Each discipline is a separate collection, with its own folder, topics, briefs and notes. All of them use the same models.

1. In **Settings**, go to **Add a discipline**. Type a name for the new folder, such as `track_biology`, and press Return. The
   app makes it next to the folder you use now. For another place, type the full path.
2. Fill in a name, the subject (a few words that complete "a knowledge base about...") and a category label, which is what
   entries are sorted by within the subject.
3. Choose **Suggest topics**, or type your own, and change the list as you like.
4. Choose **Add discipline**.

Once there are two, you switch between them with the **Discipline** box at the top of every page. **Remove this discipline**
only takes it off the list on your computer. Its folder stays as it is.

## Everyday use

- **Add:** paste links, one per line, upload a PDF or a text file of links, or paste the text of an article. On a Mac, the
  **Notes** tab finds links in the notes named in Settings, including links shared from Apple News. Work goes on in the
  background, and the page shows its progress.
- **Library:** search and filter, open an entry to read, edit or delete it, and download the list as CSV or JSON.
- **Briefs:** choose entries by question, topic or date, or choose **Create brief from these** in the Library. Finished briefs
  are saved in the `briefs` folder of the collection.
- **Topics:** rename, merge, add and approve topics.

Some sites do not allow automated reading. The app respects that and asks you to paste the text.

## Share a collection

1. Put the collection in a Google Drive folder and share that folder. People who add or edit need **Editor** access.
2. Each person installs this app and Google Drive for desktop.
3. In Google Drive on the web, each person opens the shared folder and chooses **Organize > Add shortcut > My Drive**.
4. In the app, they choose that folder: under **Shared folder** when setting up, or under **Add a discipline** if they already
   have a collection. The name, subject and topics come with it.

Everyone should use the same version of the app. An older version may refuse to open a newer collection. On Linux, Google offers
no Drive app, so you need another tool that keeps a folder in sync.

Think about copyright and privacy before you share: a collection holds the full text of its sources.

## Update

```
git pull
conda env update -f environment.yml
```

Then stop the app and start it again.

## Where things are kept

- **Your collection folder** has every entry, source text, topic and brief, mostly as readable JSON files. Back up this folder.
- **Your computer** has the settings, the work queue, the search index and logs. The path is at the bottom of Settings.

The app only accepts connections from your own computer, and Streamlit's usage statistics are turned off.

## If something goes wrong

| What you see | What to do |
|---|---|
| "Ollama is not running" | Open the Ollama app, or run `ollama serve`, then choose **Check again** |
| A model is missing from the list | Install it with `ollama pull`, then reload the page, or turn on **Show all text models** |
| "This site does not allow automated reading" | Paste the text of the article |
| "That folder does not exist" | Check that Google Drive is running, and that the path is complete |
| Work is waiting | Read the message beside it on the Add page. If processing was interrupted, choose **Process now** |

For anything else, open an issue on GitHub. Say which system you use and what the page said. Look through log files before you
attach them, because they can contain paths with your name.

## For developers

```
python -m pytest
```

The tests need neither Ollama nor the internet. The pages are in `app_pages`, everything else is in `cybernews`, and designs and
test records are in `docs`.

## License

[MIT](LICENSE)
