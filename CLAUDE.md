## Design
- Log to stdout/stderr only, without a timestamp of your own: journald stamps lines.
  Only SQLMesh stamps its own lines, as its format is hardcoded.
- Credentials are podman secrets.

## Code style
- Black style, enforced with ruff. Keep black's line length.
- Comments explain *why* only, never *what*. For difficult logic they may explain *how*.
- Simpler code means removing code, not comments or blank lines.
- Simplify by removing code, never by removing comments or empty lines.
- Define `dict` keys as constants, unless a key is used only once.
- Give variables with a unit a unit postfix, e.g. `distance_m`, `speed_kmh`,
  `money_eur`. Prefer SI and other internationally standardized units.
- Write classes top-down: class variables, subclasses, methods: private, public, dunder.
- Prefer dict(mykey = myvalue) over {"mykey": myvalue} for readability, unless the key 
  is a variable or expression.
- Prefer `|` to merge dicts, not `**` unpacking.
- Minimize cognitive complexity by elegant architecture.
- Avoid generic words in docstrings and identifiers, e.g. "compute", "comes", "others", 
  "value", "data", "rows", etc. Instead, use domain-specific words or words that 
  describe the specific purpose of the function or variable.
- Make use of dunder methods:
    - `__iter__(self) -> Iterator[..]` instead of `for e in my_collection.elements` or
        `my_collection.elements.values()`.
    - `__getitem__(self, key)` instead of `my_collection.get(key)`
    - `__len__(self) -> int` instead of `my_collection.count()` or `len(my_collection.elements)`
    - `__str__(self) -> str` instead of `my_collection.to_string()`
    - `__call__(self, ...)` instead of `my_collection.most_important_job(...)`
    - `__eq__(self, other) -> bool` instead of `my_collection.equals(other)`
    - `__repr__(self) -> str` instead of `my_collection.debug_string()`
    - `__bool__(self) -> bool` instead of `my_collection.is_empty()`
    - `__add__(self, other)` instead of `my_collection.add(other)`
- Use only absolute imports.
- Prefer `str | None` and builtin generics, not `typing.Optional` or `typing.List`.

## Docstrings
- Google style with Markdown (single backticks). No reStructuredText, no NumPy style.
- Do not repeat default values, or types already given in type hints.
- Module docstrings: the first line states plainly what the module contains, e.g.
  "Functions for …" or "Classes that …". No metaphors, no personification, no sentence
  fragments. A second paragraph says what pgmesh uses the module for.

# Misc:
- Simplicity first: minimum code for the stated problem, no speculative abstractions.
- Install Python packages with uv, never pip.
- Keep changes minimal, and explain briefly what changed and why it was necessary.
- Example names are John Doe, Max Mustermann, Joe Bloggs, Bob Smith, John Q. Public,
  Average Joe, Jean Dupont, Paul Martin, Matti Meikäläinen, Jón Jónsson, Jos Bleau,
  Pinco Pallino. Do not use other names.
- Prefer a suitable dependency over own code, even if it does only partially what is
  required; ask the user whether the requirement can change.
- Do not commit by yourself.
- Only use the public API of packages. Never edit bundled libraries.
- `README.md` addresses someone *using* pgmesh: concise, novice level, no technical
  details.

## Tests
- Name unit tests after the tested requirement, shorter than 80 characters, e.g.
  `test_shall_raise_an_exception_if_invalid_parameters_are_given`. Omit the name of
  the function under test if the test suite or class already mentions it.

# AI Language
- Avoid phrases typical of AI writing, including:
  - Animate words for inanimate objects, e.g. "the code lives in folder xyz".
  - "it is worth stating plainly".
  - Contrastive negation ("not X, but Y"), e.g. "metrics document, they don't
    compute".
  - Personification of systems, e.g. "git trusts certificate xy". 
  Be accurate about what actually happens, e.g. setting a configuration option to trust certificate xy.
- Do not leave out "that" where it would make the sentence clearer.
- Use "privileges" in postgresql context, not rights or permissions.

## Good / Bad examples
The following examples shall illustrate the style and desired quality of comments and 
docstrings. The examples have been taken from various projects. 

- *Bad*: Return the rows it returned as they are kept.
  *Reason*: The sentence makes no sense. I don't know what that means. 
  *Good*: "Return the given rows without change"

- *Bad*: A column of measured values, documented by its docstring.
  *Reason*: Very unhelpful. A docstring always documents stuff. So no new information.

- *Bad*: Return a query of no rows, as a metric without a body only documents.
  *Reason*: It is grammatically so poor that I don't understand it.

- *Bad*: Return the elements it depends on.
  *Reason*: That is the pronoun game from the movies. What is "it"? 
  *Good*: Return the elements this element depends on.

- *Bad*: Return a copy with some attributes changed.
  *Reason*: No rationale for why this is done.

- *Bad*: Return what Puddles provides for a function without a body.
  *Reason*: It sounds like "Lets see what puddles happen to have for a function without a body". 
  *Good*: "Automatically derive a sensible return value for functions without a body."

- *Bad*: Return a filter's current value as Python values of the type of its choices.
  *Reason*: I do not understand that.

- *Bad*: Return when a source's rows were first fetched for some panels, if ever.
  *Reason*: Unclear. 
  *Good*: Return the timestamp when the given sources were fetched for the given panels.

- *Bad*: Return [return type hint] that [given parameters] have/show/request. 
  *Reason*: No information that provides any insight. Avoid that sentence pattern. 

- *Bad*: Metrics, filters and sources come with their meanings. Filters also come with   
  their values, and sources with the time their rows were first fetched."
  *Reason*: Nonsensical. The word "comes" looks like a standin for "I don't know what I 
  am doing", because its so gerneral and can mean anything.

- *Bad*: Return what an element's function returned as rows.
  *Reason*: Literally means "return what something else already returned" which provides 
  no information.

- *Bad*: The placed panels a page shows, in the order to draw them.
  *Reason*: No information. 
  *Good*: "Represents the location of each panel on a page.

- *Bad*: What the page shows, a default text for a personal dashboard.
  *Reason*: No meaning. 
  *Good*: Return a short descriptive text about the dashboard.

- *Bad*: Return the metrics that the page's panels show, in the order of definition.
  *Reason*: Weird phrasing. 
  *Good*: Return the metrics that are used on the current page by any panel.

- *Good*: A dictionary mapping probabilities (1% to 99%) to their corresponding z-values.
  Each key represents the probability in percent that the computed wilson score will 
  contain the true proportion of successes in a binomial distribution. The values are 
  the corresponding z-values, which are used in the Wilson score confidence interval.
  *Reason*: The docstring is clear, concise, and only provides information that that 
  the code does not already provide.

- *Good*: Compute the Wilson score confidence interval for a binomial proportion.
  According to Newcombe, R.G. (1998). "Two-sided confidence intervals for the single
  proportion: Comparison of seven methods". Statistics in Medicine. 17 (8): 857-872
  the Wilson method "performs well, and has the advantage of a simple closed form,
  equally applicable whether n is 5 or 50 million".
  *Reason*: The docstring explains why a design decision was made. It contains only
  information that the code does not provide.

- *Good*: Generate a range of Decimal values from start to stop with a given step.
  *Reason*: The docstring provides all required information in a single brief line 
  without making the sentence grammatically incorrect. 

- *Good*: Check if a function is monotonic over a range of Decimal values. A strictly 
  monotonic function is one that is either increasing or decreasing throughout the 
  specified range, meaning it does not change direction and it does not have any flat 
  sections.
  *Reason*: The docstring explains concepts that not every reader knows by heart.

- *Good*: Checks whether the given function preserves the sign of its argument.
  *Reason*: The docstring is clear and simple.

- *Good*: Update database permissions. Overwriting this method is necessary since the 
  current permissions are not available in the model's save method, because m2m fields 
  are set in `ModelAdmin.save_related()` afterwards.
  *Reason*: The docstring provides a reason why the method exists.

- *Good*: Creates database permissions to assign to a user. Creates django permissions 
  that reflect what a corresponding database user is allowed to do when directly logged 
  into the database. These permissions are translated into database privileges and 
  granted to a user when a user is saved.
  *Reason*: The docstring provides context: It explains how the method fits into the 
  larger system.

- *Good*: Grants / Revokes permissions in the database. This method is called both in 
  User.save() as well as ModelAdmin.save_related(). If the admin interface is used, 
  permissions are set after User.save() has been called. Likewise, if the User model is 
  used in isolation, permissions might already be available in User.save(). Therefore, 
  granting / revoking permissions is done using this method in both of the above 
  mentioned methods.
  *Reason*: The docstring provides context: It explains how the method fits into the 
  larger system.

