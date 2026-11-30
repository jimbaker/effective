/-!
# The JSON the vector programs print

Each `*Vectors.lean` program evaluates a model on finite inputs and prints the rows as JSON, which
a Python conformance test reads (`just formal-vectors`). These are the printers they share. They
escape nothing, so every key and string value a vector prints must hold no quotation mark,
backslash or control character; the fixed fixtures hold names and tags only.
-/

namespace Vectors.Json

/-- A double-quote, kept out of the interpolation grammar. -/
def q : String := "\""

/-- A JSON string, for text with no quotation mark, backslash or control character. -/
def str (s : String) : String := q ++ s ++ q

/-- A JSON `"key": value` pair, the value already rendered. -/
def kv (k v : String) : String := q ++ k ++ q ++ ": " ++ v

/-- A JSON object of rendered pairs. -/
def obj (fields : List String) : String := "{" ++ String.intercalate ", " fields ++ "}"

/-- A JSON array of rendered values. -/
def arr (items : List String) : String := "[" ++ String.intercalate ", " items ++ "]"

/-- A JSON boolean. -/
def flag (b : Bool) : String := if b then "true" else "false"

/-- A file of rows: one rendered row per line, inside one array. -/
def rows (rs : List String) : String := "[\n" ++ String.intercalate ",\n" rs ++ "\n]"

end Vectors.Json
