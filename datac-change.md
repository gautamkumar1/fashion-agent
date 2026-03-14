# How to Add a New CSV So the System Uses It

Follow these steps in order. When you finish, the new list (table) will have data and the chat bot will be able to answer questions about it.

We use the **Brand** list as the example below. Your project already has a file `data/csv files/brand.csv` that looks like this:

```
BRAND_ID,BRAND_NAME,EMAIL
86010100,GAP,contact@gap.com
86010200,"American Eagle",contact@ae.com
86010300,HM,contact@hm.com
...
```

- **First row** = column names (BRAND_ID, BRAND_NAME, EMAIL). The system uses these names to know which column is which.
- **Other rows** = one row per brand (GAP, American Eagle, HM, etc.).

When you add a *new* CSV, you will do the same kind of thing: one row per item, and the first row must be the column names.

---

## Step 1: Define the new table in the schema

**File to open:** `prisma/schema.prisma`

Here you describe the new table: its name and the columns.

**Example (Brand):**  
The Brand table has three pieces of information: an ID number, a name, and an optional email. In the schema it looks like this:

- A **model** named `Brand` (one word, capital B).
- **Columns:** `id` (number), `name` (text), `email` (text, optional).
- At the end, `@@map("brand")` tells the database to use the name `brand` for this table.

So the CSV columns **BRAND_ID**, **BRAND_NAME**, **EMAIL** become the schema fields **id**, **name**, **email**. The first row of your CSV (the headers) will be connected to these fields in Step 4.

If your new table *links* to another (e.g. “this row belongs to that product”), you add that link here too. Brand is linked from Product (each product has one brand).

**Need help with how to write the schema?**  
Use the official Prisma guide:

**→ [Prisma: Data model – how to define models](https://www.prisma.io/docs/orm/prisma-schema/data-model)**

---

## Step 2: Apply the schema and refresh the code

Run these two commands from the project folder:

```
prisma migrate dev --name add_<your_table>
prisma generate
```

Replace `<your_table>` with your table name (e.g. `add_region`).  
The first command creates the new table in the database. The second updates the code that talks to the database.

---

## Step 3: Add your CSV file

- Put your CSV file in the folder: **`data/csv files/`**
- Name the file the same as the table name, with `.csv`  
  **Example:** the Brand table uses the file **`brand.csv`** in that folder.
- The **first row** of the CSV must be the column names (like BRAND_ID, BRAND_NAME, EMAIL in brand.csv). The rest of the rows are the actual data.

---

## Step 4: Tell the load script about your CSV

**File to open:** `scripts/load_csv_data.py`

You do two things:

1. **At the top:** Add your new model name to the list of imports (e.g. `Brand`). So the script knows about your new table.
2. **Inside `main()`:** Add a small block that reads your CSV and fills the table.

**Example (Brand):**  
The script looks for the file `brand.csv`. For each row it reads:
- **BRAND_ID** → goes to the field **id**
- **BRAND_NAME** → goes to the field **name**
- **EMAIL** → goes to the field **email**

So the column names in your CSV (first row) must match what you use in the script (e.g. `r["BRAND_NAME"]`). You can copy the style of the Brand block and change the file name, column names, and model name for your new table. If your new table depends on another (e.g. products depend on brands), load that other table first.

---

## Step 5: Load the data

Run:

```
python scripts/load_csv_data.py
```

The script reads all CSVs (including your new one) and inserts the rows into the database. After this, your new table has the data from the CSV.

---

## Step 6: Allow the bot to see this table (schema loader)

**File to open:** `app/services/schema_loader.py`

- Find the list **ALLOWED_MODELS**. Add your **model name** with a capital first letter (e.g. `Brand`, `Region`).
- If your table has a link to another table, add that link to **JOIN_RELATIONS** in the same format as the ones already there (e.g. product → brand).

---

## Step 7: Add the table for search/embeddings (schema chunker)

**File to open:** `app/services/schema_chunker.py`

This step is the same whether you use **Qdrant** or **Pinecone** for the chat bot’s schema search.

- Add your **table name** in lowercase (e.g. `brand`, `region`) to the list **ALLOWED_TABLES**.
- If your table links to others, add those links to **VERIFIED_JOIN_RELATIONS** in the same format as the existing ones.
- In **\_table_definition_chunks()**, find the list **tables**. Add one new item for your table: table name, a short description (what it is and when to use it), whether it is tied to a customer (true/false), related tables, and common intents. Copy the format from the **brand** entry (or any other) in that list.

---

## Step 8: Refresh the schema used by the bot

After you change the schema chunker (Step 7), you must reload the schema into your search store so the bot can use the new table. Run **one** of these, depending on what you use:

**If you use Qdrant:**

```
python scripts/load_schema_embeddings.py
```

To rebuild the Qdrant collection from scratch, add `--recreate` at the end.

**If you use Pinecone:**

```
python scripts/load_sql_schema_pinecone.py
```

To clear the schema in Pinecone and reload from scratch, add `--recreate` at the end.

Both scripts use the same schema chunks from Step 7; they only differ in where the data is stored (Qdrant vs Pinecone).

---

## How to Add Another PDF for RAG (Document Search)

RAG is the feature that lets the chat bot answer questions using your own documents (PDFs or Word files). To add a new PDF so the bot can use it:

**Step 1: Put the file in the right folder**

- Place your new PDF (or `.docx` file) in the folder: **`data/Pdfs1`**
- You do **not** need to change any code. The scripts read every PDF and DOCX file in that folder.

**Step 2: Run the load script for your setup**

Run **one** of these, depending on where you store RAG data:

**If you use Qdrant for RAG:**

```
python scripts/load_pdf_rag.py
```

This reads all files in `data/Pdfs1`, turns them into searchable chunks, and stores them in Qdrant. Your new PDF will be included.  
To delete the old RAG data and reload everything from scratch, add `--recreate` at the end.

**If you use Pinecone for RAG:**

```
python scripts/load_pdfs1_openai_pinecone_rag.py
```

This reads all files in `data/Pdfs1`, turns them into searchable chunks, and stores them in Pinecone (in the “rag” area). Your new PDF will be included.  
To clear the RAG area in Pinecone and reload everything from scratch, add `--recreate` at the end.

You can also point to a different folder with `--data-dir path/to/folder` if your PDFs are not in `data/Pdfs1`.

**Done.** The bot will now use the new document when answering questions from your knowledge base.

---

**You’re done.** The new data is in the database and the chat bot will use the new table. Use **brand** and **brand.csv** as your reference: same idea, different file and table name.
