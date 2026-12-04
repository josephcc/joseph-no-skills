import Testing
@testable import PrompterCore

/// The iOS/macOS 26 speech analyser sends finished stretches of text, which never change, and a
/// guess at what follows, which the next guess replaces. Joined, they read like the older
/// recogniser's growing transcript, which is what the tracker follows.
@Suite struct VolatileTranscripts {
  @Test func aGuessIsReplacedByTheNextGuess() {
    var t = VolatileTranscript()
    #expect(t.apply("so the", isFinal: false) == "so the")
    #expect(t.apply("so the basic", isFinal: false) == "so the basic")
    #expect(t.apply("so the basics unit", isFinal: false) == "so the basics unit")
  }

  @Test func aFinishedStretchStaysAndTheGuessStartsAfterIt() {
    var t = VolatileTranscript()
    _ = t.apply("so the basic unit", isFinal: false)
    #expect(t.apply("So the basic unit", isFinal: true) == "So the basic unit")
    #expect(t.apply("of knowledge", isFinal: false) == "So the basic unit of knowledge")
    #expect(t.apply(" of knowledge in our system ", isFinal: true) == "So the basic unit of knowledge in our system")
    #expect(t.apply("is a", isFinal: false) == "So the basic unit of knowledge in our system is a")
  }

  @Test func anEmptyGuessClearsTheOldOne() {
    var t = VolatileTranscript()
    _ = t.apply("hello", isFinal: true)
    _ = t.apply("there", isFinal: false)
    #expect(t.apply("", isFinal: false) == "hello")
  }
}
