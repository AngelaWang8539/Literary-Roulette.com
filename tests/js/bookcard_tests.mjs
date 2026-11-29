// Book card text tests. Run: node tests/js/bookcard_tests.mjs
import assert from "node:assert/strict";
import { formatAuthor, cleanGenres } from "../../static/js/bookcard.js";

let n = 0; const eq = (a, b, m) => { assert.deepEqual(a, b, m); n++; };
eq(formatAuthor("Standish, Burt L., 1866-1945; Owen, Robert Emmett, 1878-1957 [Illustrator]"),
  { by: "Burt L. Standish", years: "1866\u20131945", roles: ["Illustrated by Robert Emmett Owen"] });
eq(formatAuthor("Doyle, Arthur Conan, 1859-1930"), { by: "Arthur Conan Doyle", years: "1859\u20131930", roles: [] });
eq(formatAuthor("Arthur Conan Doyle"), { by: "Arthur Conan Doyle", years: "", roles: [] });
eq(formatAuthor("Anonymous"), { by: "Anonymous", years: "", roles: [] });
eq(formatAuthor("Homer, active 9th century B.C."), { by: "Homer", years: "", roles: [] });
eq(formatAuthor("Smith, John, Jr., 1850-1900").by, "John Smith Jr.");
eq(formatAuthor("Austen, Jane, 1775-1817; Brock, C. E. (Charles Edmund), 1870-1938 [Illustrator]; Rhys, Ernest [Editor]").roles,
  ["Illustrated by C. E. (Charles Edmund) Brock", "Edited by Ernest Rhys"]);
eq(formatAuthor("Marx, Karl, 1818-1883; Engels, Friedrich, 1820-1895").by, "Karl Marx & Friedrich Engels");
eq(formatAuthor("Marx, Karl, 1818-1883; Engels, Friedrich, 1820-1895").years, "");
eq(formatAuthor("A, B; C, D; E, F").by, "B A et al.");
eq(formatAuthor("Dumas, Alexandre, 1802-").years, "1802\u2013");
eq(formatAuthor("Translator only [Translator]").by, "Translator only");
eq(formatAuthor(""), { by: "", years: "", roles: [] });
eq(formatAuthor(null).by, "");
eq(cleanGenres(["Category: Humour", "Category: Adventure", "Novels", "humour", "  ", "Category:"]), ["Humour", "Adventure", "Novels"]);
eq(cleanGenres(undefined), []);
console.log("  ok   book card tests (" + n + " checks)");
