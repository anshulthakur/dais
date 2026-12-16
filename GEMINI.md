# DAIS: Do as I say

Lightweight agent script to make the LLMs, 'do as I say'.

### HaySack - Substitute for 'Hey sec(retary)'
The word to activate this script via voice.


## Rules to abide by

### Refactor and condense instead of incremental grift
* Instead of blindly adding every new feature as a standalone code addition, always consider refactoring the existing logic to include the incoming feature instead of incurring performance and design penalties of doing the same thing multiple times.


### Incremental Execution & Atomic Commits Protocol
* **Single Task / Step-by-Step Execution:** When addressing multi-item feedback, user reviews, or backlog items, execute one item at a time rather than bundling multiple distinct fixes together.
* **Granular Verification:** Verify and test each item independently so changes can be cleanly reviewed and staged in separate git commits before proceeding to the next task.

### Testing Protocols
* **Test Coverage:** Any functional addition to the backend or frontend must also be accompanied by creation or updation of test cases to ensure maximum code coverage.
* **Test-Driven Bugfixing:** When performing a bugfix, write a test first to reproduce the issue, verify that it fails, then write the fix, and test again to confirm it passes.
* **Targeted Test Execution:** Only run tests for the component(s) that changed:

### DRY principle
* For python, put imports on the top of the file instead of importing at the place of first use.

### Git commit control
* Do not commit anything to git without explicitly asking for permission