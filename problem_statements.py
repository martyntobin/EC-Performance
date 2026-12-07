"""Problem statement form vocabulary and plan classification mapping."""
WSM_MODELS = {
    'Fixed Infrastructure': 'Fixed Assets', 'Ops Plan': 'Operating Plan',
    'External': 'External Factors', 'Performance Management': 'Performance and Change Management',
    'Fleet': 'Fleet', 'People': 'People', 'Recovery': 'Recovery',
}
LDG_AREAS = ('Kings Cross to Stoke (South)', 'Stoke to Heck/Adwick (Central)',
             'Heck to Berwick upon Tweed (North)', 'Scotland', 'Whole Route')
ORGANISATIONS = {
    'Network Rail': 'Network Rail', 'CrossCountry': 'CrossCountry',
    'First Hull Trains': 'Hull Trains', 'Govia Thameslink Railway - GN': 'Great Northern',
    'Govia Thameslink Railway - TL (N)': 'Thameslink', 'Grand Central': 'Grand Central',
    'London North Eastern Railway': 'LNER', 'Lumo': 'Lumo',
    'Northern Trains Ltd.': 'Northern', 'TransPennine Trains': 'TransPennine Express',
}
IMPACTS = ('Very Low', 'Low', 'Medium', 'High', 'Very High')
IMPACT_FIELDS = (('right_time_impact','Right-Time Impact'), ('t3_impact','Time to 3 Impact'),
                 ('cancellations_impact','Cancellations Impact'), ('customer_impact','Customer Impact'),
                 ('reputation_impact','Reputational & Stakeholder'))
