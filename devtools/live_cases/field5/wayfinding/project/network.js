(function (root) {
  const network = {
    stops: {AQ: 'Aquarium Gate', BR: 'Bridge Hall', CL: 'Clocktower', DK: 'Dock Steps', EX: 'Exchange',
            HB: 'Harbor Berth', LP: 'Lantern Plaza', WK: 'Workshop Yard', IS: 'Island Pier'},
    edges: [
      ['e01','AQ','BR',2,'Blue',true], ['e02','BR','CL',2,'Blue',true], ['e03','CL','HB',3,'Blue',false],
      ['e04','AQ','DK',1,'Gold',false], ['e05','DK','EX',2,'Gold',false], ['e06','EX','HB',2,'Gold',true],
      ['e07','BR','LP',3,'Teal',true], ['e08','LP','HB',3,'Teal',true], ['e09','CL','EX',2,'Blue',true],
      ['e10','LP','WK',2,'Teal',true], ['e11','WK','HB',1,'Teal',true], ['e12','DK','WK',2,'Gold',true],
      ['e13','AQ','IS',5,'Ferry',true]
    ].map(([id,a,b,minutes,line,stepFree]) => ({id,a,b,minutes,line,stepFree})),
    disruptions: {
      normal: {label:'Normal service',closed:[]},
      footbridge: {label:'Footbridge works',closed:['e03','e04','e06']},
      lift: {label:'Lantern lift outage',closed:['e07','e08','e11']},
      pier: {label:'Island pier closed',closed:['e13']}
    }
  };
  if (typeof module === 'object' && module.exports) module.exports = network;
  if (typeof window === 'object') root.HARBOR_NETWORK = network;
})(globalThis);
