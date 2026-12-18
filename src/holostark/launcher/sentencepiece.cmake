# The pinned SentencePiece appends CMAKE_SOURCE_DIR unquoted to the raw
# -fmacro-prefix-map flag. Escape spaces only within its subproject.
string(REPLACE " " "\\ " CMAKE_SOURCE_DIR "${CMAKE_SOURCE_DIR}")
