import test from "node:test";
import assert from "node:assert/strict";
import { greet } from "../app/main.mjs";

test("trim and greet", () => assert.equal(greet(" Ada "), "Hello Ada"));
test("reject empty input", () => assert.throws(() => greet(" "), /name required/));
