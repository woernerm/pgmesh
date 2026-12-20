## Engine tests
All tests in this folder are whitebox tests of the engine. They have access to the
internals of the engine and test them without a running container:

- Import the engine's modules and call its Python functions and classes directly.
- Test the engine's logic in isolation, e.g. one function or class per test.
