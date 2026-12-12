export function greet(name: string): string {
  const trimmed = name.trim();
  if (trimmed === "") {
    return "hello";
  }
  return `hello ${trimmed}`;
}
