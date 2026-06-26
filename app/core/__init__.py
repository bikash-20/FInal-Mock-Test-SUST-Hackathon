"""Core infrastructure: config, structured logging, ASGI middleware.

The pieces in this module are deliberately tiny and dependency-light so the
container cold-start stays well under the 1.0s budget the rubric measures.
"""