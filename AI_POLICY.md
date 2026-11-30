# AI Policy

LLMs are great fun and very powerful, and with great power comes great responsibility.
Unfortunately in an open source project, drive-by contributors get all the fun and maintainers all the responsibility.
This makes the value of most AI contributions negative: It saves minimal effort prompting an agent, and costs significant extra review effort.
With that in mind:

- If you're not a maintainer, please open an issue before opening a PR for anything more than a few lines
- Spend your tokens on issues with an agreed scoped and design
- Never submit code you don't understand
- Prefer human-authored communication for anything you care about
- Local LLMs are a honking great idea, we should experiment more with those.

## As maintainers

Apicula predates LLMs, and we intend to maintain a carefully curated architecture.
But there is no doubt that LLMs can greatly expedite mechanical work which we will take full advantage of.

Agentic changes are spread across several sessions[^1]:
1. Design exploration with human decision making and spec sign-off
2. Implementation[^2]
3. Independent LLM review, GOTO 2.
4. Final human review

LLMs will primarily be used in non-production code:
- debugging
- improving test coverage[^3]
- reverse engineering[^4]

We are not afraid to use LLMs for
- trivial fixes
- mechanical transformations[^5]

Larger agentic changes to production code will be weighed carefully on a case by case basis.
We are under no commercial pressure to slopify our code in the name of velocity,
so we can slowly adjust our appetite based on real-world feedback.
The leading question should be:
Does this change increase the quality and maintainability of the project?

[^1]: I would gladly share my setup if this is useful to anyone
[^2]: the way I think of it is that the design is the intellectual work and implementation should feel like you could hand off the work to an intern
[^3]: it can't be overstated how important this is for building confidence in agentic changes
[^4]: in a sense that's almost the whole project, understanding how these FPGAs work
[^5]: this is kind of a loophole that's good actually: when you can go form a failed test[^3] to a proven fix by mechanically translating reverse engineered[^4] assembly to python
