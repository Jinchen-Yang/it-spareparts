export interface EndpointSpec {
  method: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  path: string;
  summary: string;
  pages: string[];
  request?: string;
  response?: string;
  notes?: string;
}

export const CONTRACT: EndpointSpec[] = [];

export function endpoint<Args extends unknown[], Result>(spec: EndpointSpec, implementation: (...args: Args) => Promise<Result>) {
  CONTRACT.push(spec);
  return implementation;
}
