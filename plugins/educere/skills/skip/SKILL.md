---
name: skip
description: Name what you already know, so Educere leaves it out
argument-hint: topics, separated by commas
disable-model-invocation: true
---

The person told Educere what they know: $ARGUMENTS

Educere has already saved this, and its message in this turn shows their whole profile. Show them
that profile and add nothing else, not even a learning note. If they gave no topics, also give this
example: `/educere:skip writing Python code, git basics`. If there is no message from
Educere, say that it could not save this.
