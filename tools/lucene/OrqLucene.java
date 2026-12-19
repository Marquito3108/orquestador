package orq;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

import org.apache.lucene.analysis.standard.StandardAnalyzer;
import org.apache.lucene.document.Document;
import org.apache.lucene.document.Field;
import org.apache.lucene.document.StringField;
import org.apache.lucene.document.TextField;
import org.apache.lucene.index.DirectoryReader;
import org.apache.lucene.index.IndexWriter;
import org.apache.lucene.index.IndexWriterConfig;
import org.apache.lucene.index.StoredFields;
import org.apache.lucene.queryparser.classic.QueryParser;
import org.apache.lucene.search.IndexSearcher;
import org.apache.lucene.search.Query;
import org.apache.lucene.search.ScoreDoc;
import org.apache.lucene.search.TopDocs;
import org.apache.lucene.store.FSDirectory;

/** Índice y consulta de documentos declarados. El código no entra: Python ya filtró las rutas. */
public final class OrqLucene {
    private OrqLucene() {}

    public static void main(String[] args) throws Exception {
        if (args.length < 1) {
            throw new IllegalArgumentException("uso: index <dir> <manifiesto> | search <dir> <consulta> <n>");
        }
        switch (args[0]) {
            case "index" -> index(Path.of(args[1]), Path.of(args[2]));
            case "search" -> search(Path.of(args[1]), Path.of(args[2]), Integer.parseInt(args[3]));
            default -> throw new IllegalArgumentException(args[0]);
        }
    }

    static void index(Path dir, Path manifest) throws Exception {
        Files.createDirectories(dir);
        var analyzer = new StandardAnalyzer();
        var config = new IndexWriterConfig(analyzer);
        config.setOpenMode(IndexWriterConfig.OpenMode.CREATE);
        try (var writer = new IndexWriter(FSDirectory.open(dir), config)) {
            for (String line : Files.readAllLines(manifest, StandardCharsets.UTF_8)) {
                if (line.isBlank()) {
                    continue;
                }
                int tab = line.indexOf('\t');
                if (tab < 1) {
                    throw new IllegalArgumentException("manifiesto sin ruta: " + line);
                }
                String rel = line.substring(0, tab);
                String body = Files.readString(Path.of(line.substring(tab + 1)), StandardCharsets.UTF_8);
                var doc = new Document();
                doc.add(new StringField("path", rel, Field.Store.YES));
                doc.add(new TextField("body", body, Field.Store.YES));
                writer.addDocument(doc);
            }
        }
    }

    static void search(Path dir, Path queryFile, int limit) throws Exception {
        String queryText = Files.readString(queryFile, StandardCharsets.UTF_8).trim();
        if (queryText.isEmpty() || !Files.exists(dir)) {
            System.out.println("[]");
            return;
        }
        var analyzer = new StandardAnalyzer();
        Query query = new QueryParser("body", analyzer).parse(QueryParser.escape(clip(queryText, 1500)));
        try (var reader = DirectoryReader.open(FSDirectory.open(dir))) {
            var searcher = new IndexSearcher(reader);
            TopDocs top = searcher.search(query, Math.max(limit, 1));
            StoredFields stored = searcher.storedFields();
            var hits = new ArrayList<String>();
            for (ScoreDoc hit : top.scoreDocs) {
                Document doc = stored.document(hit.doc);
                hits.add("{\"path\":" + json(doc.get("path")) + ",\"snippet\":" + json(snippet(doc.get("body"), queryText)) + "}");
            }
            System.out.println("[" + String.join(",", hits) + "]");
        }
    }

    static String snippet(String body, String query) {
        if (body == null || body.isEmpty()) {
            return "";
        }
        String lower = body.toLowerCase(Locale.ROOT);
        String[] terms = query.toLowerCase(Locale.ROOT).split("\\W+");
        int width = 900;
        int best = 0;
        int bestScore = -1;
        for (int i = 0; i < lower.length(); i += 60) {
            int end = Math.min(lower.length(), i + width);
            String window = lower.substring(i, end);
            int score = 0;
            for (String term : terms) {
                if (term.length() < 3 || !window.contains(term)) {
                    continue;
                }
                score += term.length() >= 5 || term.chars().anyMatch(Character::isDigit) ? 4 : 1;
            }
            if (score > bestScore) {
                bestScore = score;
                best = i;
            }
            if (end == lower.length()) {
                break;
            }
        }
        int start = Math.max(0, best - 40);
        int end = Math.min(body.length(), start + width);
        return body.substring(start, end).replace('\n', ' ').replace('\r', ' ');
    }

    static String clip(String text, int max) {
        return text.length() <= max ? text : text.substring(0, max);
    }

    static String json(String value) {
        if (value == null) {
            return "\"\"";
        }
        return "\"" + value.replace("\\", "\\\\").replace("\"", "\\\"").replace("\n", " ").replace("\r", " ") + "\"";
    }
}
