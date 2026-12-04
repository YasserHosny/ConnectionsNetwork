import '@assistant-gateway/voice-capture';

describe('the voice-capture widget', () => {
  it('registers ag-voice-capture when imported', () => {
    expect(customElements.get('ag-voice-capture')).toBeDefined();
  });
});
