import { describe, it, expect } from "vitest";
import type {
  ChannelDetail,
  ChannelMember,
  Member,
} from "@/api/generated/endpoints";
import {
  getChannelDisplayName,
  getChannelFlagUrls,
  getChannelMemberNations,
  getChannelSubtitle,
  getMessageSenderLabel,
  isGroupChannel,
} from "./channelUtils";

const member = (id: number, nation: string, overrides: Partial<Member> = {}) =>
  ({
    id,
    userId: id,
    name: `Player ${id}`,
    picture: null,
    isCurrentUser: false,
    isBot: false,
    botKind: null,
    nation,
    eliminated: false,
    kicked: false,
    isGameCreator: false,
    nmrExtensionsRemaining: 0,
    civilDisorder: false,
    seekingReplacement: false,
    replaceable: false,
    ...overrides,
  }) as Member;

const publicChannel = {
  id: 1,
  name: "Public Press",
  private: false,
} as ChannelDetail;

const variantNations = [
  { name: "England", flagUrl: "england.svg", color: "#ff0000" },
  { name: "Italy", flagUrl: "italy.svg", color: "#00ff00" },
];

describe("getChannelDisplayName", () => {
  it("prefers the name the players gave the channel", () => {
    const channel = {
      id: 2,
      name: "England, Italy",
      title: "The great alliance",
      private: true,
    } as ChannelDetail;

    expect(getChannelDisplayName(channel, "England")).toBe(
      "The great alliance"
    );
  });

  it("falls back to the other nations when the channel has no name", () => {
    const channel = {
      id: 2,
      name: "England, Italy",
      private: true,
    } as ChannelDetail;

    expect(getChannelDisplayName(channel, "England")).toBe("Italy");
  });
});

describe("getChannelSubtitle", () => {
  it("names the players behind the nations when the channel has no name", () => {
    const channel = {
      id: 2,
      name: "England, Italy",
      private: true,
    } as ChannelDetail;
    const members = [member(1, "England"), member(2, "Italy")];

    expect(getChannelSubtitle(channel, members, "England")).toBe("Player 2");
  });

  it("lists the nations when the channel has a name of its own", () => {
    const channel = {
      id: 2,
      name: "England, Italy",
      title: "The great alliance",
      private: true,
    } as ChannelDetail;
    const members = [member(1, "England"), member(2, "Italy")];

    expect(getChannelSubtitle(channel, members, "England")).toBe("Italy");
  });

  it("is empty for a public channel, whose title says everything", () => {
    expect(getChannelSubtitle(publicChannel, [], "England")).toBeNull();
  });

  it("is empty when no member holds the nation any more", () => {
    const channel = {
      id: 2,
      name: "England, Italy",
      private: true,
    } as ChannelDetail;

    expect(
      getChannelSubtitle(channel, [member(1, "England")], "England")
    ).toBeNull();
  });
});

describe("getChannelFlagUrls", () => {
  it("shows one flag per seat when a replaced member still sits in the channel", () => {
    const members = [
      member(1, "England"),
      member(2, "Italy", { kicked: true }),
      member(3, "Italy"),
    ];

    expect(
      getChannelFlagUrls(publicChannel, members, "England", variantNations)
    ).toEqual([
      { flagUrl: "england.svg", color: "#ff0000" },
      { flagUrl: "italy.svg", color: "#00ff00" },
    ]);
  });

  it("takes private channel flags from the channel name rather than the member list", () => {
    const privateChannel = {
      id: 2,
      name: "England, Italy",
      private: true,
    } as ChannelDetail;

    expect(
      getChannelFlagUrls(privateChannel, [], "England", variantNations)
    ).toEqual([{ flagUrl: "italy.svg", color: "#00ff00" }]);
  });
});

describe("getChannelMemberNations", () => {
  it("includes the player details used by the member avatar", () => {
    const members = [
      member(1, "England", { picture: "alice.png", name: "Alice" }),
      member(2, "Italy", {
        name: "Automaton 1",
        isBot: true,
        botKind: "basic",
      }),
    ];

    expect(
      getChannelMemberNations(publicChannel, members, variantNations)
    ).toEqual([
      {
        name: "England",
        playerName: "Alice",
        playerPicture: "alice.png",
        playerUserId: 1,
        playerIsBot: false,
        playerBotKind: null,
        flagUrl: "england.svg",
        color: "#ff0000",
      },
      {
        name: "Italy",
        playerName: "Automaton 1",
        playerPicture: null,
        playerUserId: 2,
        playerIsBot: true,
        playerBotKind: "basic",
        flagUrl: "italy.svg",
        color: "#00ff00",
      },
    ]);
  });
});

describe("channels with only the current member", () => {
  const soloChannel = {
    id: 3,
    name: "England",
    private: true,
  } as ChannelDetail;

  it("shows the current nation's flag", () => {
    expect(
      getChannelFlagUrls(soloChannel, [], "England", variantNations)
    ).toEqual([{ flagUrl: "england.svg", color: "#ff0000" }]);
  });

  it("is not a group channel", () => {
    expect(isGroupChannel(soloChannel, [], "England")).toBe(false);
  });
});

describe("isGroupChannel", () => {
  it("is false for a direct channel between two nations", () => {
    const channel = {
      id: 2,
      name: "England, Italy",
      private: true,
    } as ChannelDetail;

    expect(isGroupChannel(channel, [], "England")).toBe(false);
  });

  it("is true for a private channel with more than one other nation", () => {
    const channel = {
      id: 2,
      name: "England, Italy, France",
      private: true,
    } as ChannelDetail;

    expect(isGroupChannel(channel, [], "England")).toBe(true);
  });

  it("is true for a public channel with more than one active member", () => {
    const members = [member(1, "England"), member(2, "Italy")];

    expect(isGroupChannel(publicChannel, members, "England")).toBe(true);
  });

  it("is true for a public channel with only one active member", () => {
    expect(
      isGroupChannel(publicChannel, [member(1, "England")], "England")
    ).toBe(true);
  });
});

const sender = (overrides: Partial<ChannelMember> = {}) =>
  ({
    id: 1,
    userId: 1,
    name: "Alice",
    picture: null,
    isCurrentUser: false,
    isBot: false,
    botKind: null,
    nation: { name: "England", color: "#ff0000" },
    isGameMaster: false,
    ...overrides,
  }) as ChannelMember;

describe("getMessageSenderLabel", () => {
  it("uses the nation name for a seated player", () => {
    expect(getMessageSenderLabel(sender())).toBe("England");
  });

  it("uses Game Master for a game master", () => {
    expect(
      getMessageSenderLabel(sender({ nation: null, isGameMaster: true }))
    ).toBe("Game Master");
  });

  it("falls back to the display name when there is no nation", () => {
    expect(getMessageSenderLabel(sender({ nation: null }))).toBe("Alice");
  });
});
