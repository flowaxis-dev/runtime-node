export function greet(input) {
  const name = input.trim();
  if (!name) throw new Error("name required");
  return "Hello " + name;
}

if (import.meta.main) console.log(greet("FlowAxis"));
