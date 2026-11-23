export function formatUser(user) {
  if (!user.name) {
    throw new Error("name is required");
  }
  return user.name.trim();
}
