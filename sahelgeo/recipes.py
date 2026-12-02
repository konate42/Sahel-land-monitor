FEATURES=['ndvi','chep','Awc','lulc','pop','granulo','inten','slope','texture','cumul','flow']
GEE_FEATURES=['ndvi','chep','Awc','granulo','inten','lulc','pop','slope','texture','cumul','flow']
REVISED_STUDY_RECIPE = "agrhymet-niger/4-etude"
REVISED_STUDY_FEATURES = [*GEE_FEATURES[:-1], "ls"]
CLASSES={1:('Dégradation très faible','#1f672a'),2:('Dégradation faible','#41ab5d'),3:('Dégradation modérée','#d9d83d'),4:('Dégradation élevée','#f59e0b'),5:('Dégradation très élevée','#bd2525')}
