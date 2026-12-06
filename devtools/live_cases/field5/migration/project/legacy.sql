CREATE TABLE legacy_cards(row_id INTEGER PRIMARY KEY, accession TEXT, title TEXT, room TEXT, revised INTEGER NOT NULL);
CREATE TABLE legacy_links(link_id INTEGER PRIMARY KEY, src_key TEXT, dst_key TEXT);
CREATE VIEW public_catalog(accession,title) AS SELECT accession,title FROM legacy_cards;
CREATE TABLE loan_counter(staff TEXT PRIMARY KEY, total INTEGER NOT NULL);
INSERT INTO loan_counter VALUES ('pat',41);
INSERT INTO legacy_cards VALUES
 (10,' j1 ','Old jar','north',1),(13,'j1',' Tie lost ','north',3),(14,'J1',' River jar ','south',3),
 (15,'j1',' ',NULL,9),(21,'m2','Map',NULL,1),(7,' n3','Net',' ',5),(34,'s4','Seal','west',2),
 (45,'q5','Quill','east',6),(1,NULL,'Unknown','hall',3),(2,' ',' ',NULL,8);
INSERT INTO legacy_links VALUES
 (8,' j1','m2'),(5,'J1','m2 '),(6,'J1','n3'),(11,'M2','s4'),(12,'n3','S4'),(13,'s4','J1'),
 (14,'S4','q5'),(15,' phantom','void'),(16,'s4',NULL),(17,'j1',' J1'),(1,NULL,NULL);
