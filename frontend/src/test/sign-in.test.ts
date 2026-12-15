import { describe, expect, it } from "vitest";
import { CLAIM_TYPES, roleSource, usersIntro } from "@/pages/admin/Users";
import { adSignInProblem, signInIntro } from "@/pages/Login";

const ways = (sso: boolean, local: boolean, ad: boolean) => ({ sso_enabled: sso, local_auth_enabled: local, ad_auth_enabled: ad });

describe("the sign-in page says which ways of signing in the server offers", () => {
  it("names Active Directory when it is switched on", () => {
    expect(signInIntro(ways(false, false, true))).toBe("Sign in with your Active Directory user name and password.");
    expect(signInIntro(ways(false, true, true))).toBe("Sign in with your Active Directory user name and password.");
    expect(signInIntro(ways(true, false, true))).toContain("Microsoft account, or with your Active Directory user name and password");
  });

  it("is unchanged where Active Directory sign-in is off", () => {
    expect(signInIntro(ways(true, false, false))).toBe("Access is restricted to your organisation's Microsoft Entra ID tenant.");
    expect(signInIntro(ways(true, true, false))).toBe("Access is restricted to your organisation's Microsoft Entra ID tenant.");
    expect(signInIntro(ways(false, true, false))).toBe("Sign in with your S.A.M. account.");
    expect(signInIntro(undefined)).toBe("Access is restricted to your organisation's Microsoft Entra ID tenant.");
  });
});

describe("a refused Active Directory sign-in", () => {
  it("never says which part was wrong", () => {
    const refused = adSignInProblem(401, "ignored");
    expect(refused).toContain("were not accepted, or your account is not permitted to sign in here");
    expect(refused).toContain("wait before trying again");
    expect(refused).not.toMatch(/group|locked|disabled|unknown|wrong password/i);
  });

  it("tells a directory outage and rate limiting apart from a refusal", () => {
    expect(adSignInProblem(503, "x")).toContain("Active Directory could not be reached");
    expect(adSignInProblem(429, "x")).toBe("Too many attempts. Wait a minute and try again.");
    expect(adSignInProblem(500, "Something else")).toBe("Something else");
    expect(adSignInProblem(undefined, "Network error")).toBe("Network error");
  });
});

describe("users and role mappings with Active Directory sign-in", () => {
  it("says where an AD user's role comes from, and offers to follow the groups again after an override", () => {
    expect(roleSource("ad").label).toBe("Active Directory groups (updated at sign-in)");
    expect(roleSource("ad").follow).toBe("Follow AD groups");
    expect(roleSource("entra").label).toBe("Entra ID (updated at sign-in)");
    expect(roleSource("entra").follow).toBe("Follow Entra");
  });

  it("describes an Active Directory group mapping and how a group may be named", () => {
    expect(Object.keys(CLAIM_TYPES)).toEqual(["group", "app_role", "ad_group"]);
    expect(CLAIM_TYPES.ad_group.column).toBe("Active Directory group");
    expect(CLAIM_TYPES.ad_group.field).toBe("Group name or distinguished name");
    expect(CLAIM_TYPES.ad_group.hint).toContain("Members of groups inside it count too");
    expect(CLAIM_TYPES.ad_group.hint).toContain("more than one group grants nothing");
  });

  it("explains on the Users page that only mapped groups can sign in, when AD sign-in is on", () => {
    expect(usersIntro(false, false)).toContain("Sign-in is through Microsoft Entra ID only");
    expect(usersIntro(false, true)).toContain("only members of a mapped Active Directory group can sign in");
    expect(usersIntro(false, true)).not.toContain("Entra ID only");
    expect(usersIntro(true, true)).toContain("Local S.A.M. accounts are enabled");
    expect(usersIntro(true, true)).toContain("only members of a mapped Active Directory group can sign in");
    expect(usersIntro(true, false)).not.toContain("Active Directory");
  });
});
