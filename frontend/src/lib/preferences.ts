import type { PreferenceField } from "@/lib/api-types";

export const preferenceGroups: {
  title: string;
  fields: readonly (readonly [PreferenceField, string])[];
}[] = [
  { title: "Existing skills", fields: [
    ["programming_languages", "Programming languages"], ["skills", "Technical skills"],
    ["frameworks", "Frameworks and tools"], ["experience_level", "Experience level"],
  ] },
  { title: "Interests and learning", fields: [
    ["interests", "Technical interests"], ["learning_goals", "Technologies and skills to learn"],
  ] },
  { title: "Soft preferences", fields: [
    ["preferred_contribution_types", "Preferred contribution types"], ["preferred_difficulty", "Preferred difficulty"],
    ["preferred_repositories", "Preferred repositories"], ["additional_preferences", "Other preferences"],
  ] },
  { title: "Strict requirements", fields: [
    ["required_languages", "Required languages"], ["required_labels", "Required labels"],
    ["required_repositories", "Required repositories"], ["required_conditions", "Other requirements"],
    ["min_stars", "Minimum repository stars"],
  ] },
  { title: "Exclusions", fields: [
    ["excluded_technologies", "Excluded technologies"], ["excluded_contribution_types", "Excluded contribution types"],
    ["excluded_labels", "Excluded labels"], ["excluded_languages", "Excluded languages"], ["excluded_repositories", "Excluded repositories"],
  ] },
];

export const preferenceFields = preferenceGroups.flatMap(({ fields }) => fields);

export function listValues(value: string) {
  return value.split(/[,\n]/).map((part) => part.trim()).filter(Boolean);
}
